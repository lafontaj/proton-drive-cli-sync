#!/usr/bin/env python3
"""
Éditeur de mappings + lanceur de synchro pour Proton Drive (multi-comptes).

Deux rôles :
  1. Éditer la liste des paires source (local) / destination (Proton Drive)
     dans un fichier JSON, lu ensuite par le moteur (proton_sync.py).
  2. Lancer la synchro directement depuis l'interface (ou copier la commande
     équivalente pour la coller dans un terminal), avec les options voulues.

Usage :
    python3 proton_mapping_editor.py                # ouvre un sélecteur de fichier
    python3 proton_mapping_editor.py mappings-user1.json
"""
__version__ = "1.49.1"   # version propre à CE fichier ; incrémentée quand il change (indépendant de GitHub)

import json
import os
import queue
import re
import sys
import socket
import threading
import time
import subprocess
import datetime
import shlex
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog, scrolledtext

# --- i18n (socle gettext du projet) ---
# Import guardé : l'absence de i18n.py ne casse rien, on affiche alors les
# chaînes source (anglais). Même pattern que mount_check dans local_watcher.
try:
    import i18n
    from i18n import _
    _HAS_I18N = True
except ImportError:
    def _(s):
        return s
    _HAS_I18N = False

# Détection du type de source (nfs/local) — module de l'étape 1.
# Importé de façon tolérante : si le fichier n'est pas là, le GUI fonctionne
# quand même, mais sans la détection automatique (on prévient l'utilisateur).
try:
    import mount_check
    _HAS_MOUNT_CHECK = True
except ImportError:
    _HAS_MOUNT_CHECK = False

try:
    import schedule_manager
    _HAS_SCHEDULE = True
except ImportError:
    _HAS_SCHEDULE = False

try:
    import realtime_manager
    _HAS_REALTIME = True
except ImportError:
    _HAS_REALTIME = False

# Réglages d'installation (chemins, présence NAS, extensions...) : une SEULE
# source de vérité partagée par le moteur, le GUI et les démons. Import
# tolérant : si absent, le GUI retombe sur les défauts historiques.
try:
    import config as appconfig
    _HAS_CONFIG = True
except ImportError:
    _HAS_CONFIG = False

# Clés de mapping inconnues du dialogue : préservées à l'édition (mapping_keys.py).
from mapping_keys import (carry_unknown_keys, arrival_conflicts, first_arrival_conflict,
                          unknown_top_level, cross_conflicts, read_mappings_document,
                          other_running_files, split_loaded, build_output, sync_mode,
                          set_sync_mode, sync_mapping_conflicts, upload_sync_holds,
                          read_sync_mappings, runnable_sync_mappings, sync_overlap)

# Relance après mise à jour du code (import tolérant : sans le module,
# l'éditeur fonctionne comme avant, sans rappel ni relance).
try:
    import code_update
except ImportError:
    code_update = None

# Assistant de démarrage (import tolérant : sans le module, pas d'assistant).
try:
    import setup_wizard
except ImportError:
    setup_wizard = None

# Moteur importé comme MODULE pour réutiliser get_remote_listing (navigateur de
# destinations Proton) — aucune logique de parsing parallèle. Import tolérant :
# sans lui, le bouton « Parcourir Proton… » affiche simplement une erreur.
try:
    import proton_sync as _ENGINE
    _HAS_ENGINE = True
except Exception:
    _ENGINE = None
    _HAS_ENGINE = False

# Sonde d'événements de la synchro deux sens : sa session (connectée ? quel
# compte ?) se lit par la logique PARTAGÉE de twoway_events — celle-là même que
# le moteur emploie avant chaque passage. Import tolérant : sans elle, la ligne
# de la sonde reste vide et la connexion ne concerne que le CLI.
try:
    import twoway_events as _TWE
except Exception:
    _TWE = None

# Moteur deux sens : la note « à réinitialiser » d'un mapping dont le dossier
# Proton a disparu se lit par sa propre fonction (needs_reset), jamais ici.
try:
    import twoway as _TW
except Exception:
    _TW = None

# Base de synchro (une par fichier de mappings) : l'éditeur y LIT les
# changements faits sur Proton ailleurs que par l'application (étape C du
# lot 2) et y efface le signal quand l'utilisateur l'a vu. Import tolérant.
try:
    import syncdb as _SDB
except Exception:
    _SDB = None

# Le cache local du moteur : la base de synchro, ou le fichier JSON tant que
# le moteur ne l'y a pas versé. Toutes les lectures et écritures de l'éditeur
# passent par ce module.
import local_cache


def TWO_SIGN_INS_TEXT():
    """Pourquoi Proton demande les identifiants deux fois (texte validé)."""
    return _("Signing in to Proton is done twice, with the same account. The "
             "first connects the Proton Drive CLI, which sends and receives "
             "your files. The second connects the events probe, which tells "
             "the program what changed on Proton: this way, two-way folders "
             "are not read in full on every pass. They are two separate "
             "programs, and each keeps its own session. That is why Proton "
             "asks for your credentials twice.")


# Classe Exclusions du moteur, réutilisée pour calculer l'empreinte d'exclusions
# effective courante (indicateur d'état « prêt » (b)) — même logique que le cache,
# aucune duplication. Import tolérant : si indisponible, l'indicateur reste prudent.
try:
    from proton_sync import Exclusions as _PS_EXCL
except Exception:
    _PS_EXCL = None

APP_TITLE = _("Mappings editor — Proton Drive sync")

# ============================================================
#  Palette et dialogues sur mesure (style Proton)
# ============================================================
# Couleurs inspirées de l'identité Proton, pour des boîtes de dialogue propres
# et cohérentes, en remplacement des messagebox natifs (police trop grasse,
# mise en page rigide).
PROTON_PURPLE = "#6d4aff"
DLG_BG = "#ffffff"
DLG_TEXT = "#1f1b2e"
DLG_MUTED = "#555577"
# Accent par type de message (la bande supérieure + le pictogramme).
DLG_KINDS = {
    "info":     {"accent": "#6d4aff", "glyph": "i",  "title": _("Information")},
    "question": {"accent": "#6d4aff", "glyph": "?",  "title": _("Confirmation")},
    "warning":  {"accent": "#e8a200", "glyph": "!",  "title": _("Warning")},
    "error":    {"accent": "#d2294b", "glyph": "✕",  "title": _("Error")},
    "success":  {"accent": "#1a9e57", "glyph": "✓",  "title": _("Success")},
}


def _safe_grab(win):
    """Pose le grab modal en s'assurant que la fenêtre est AFFICHABLE. Sur
    certains gestionnaires de fenêtres, grab_set() sur une fenêtre pas encore
    mappée lève « grab failed: window not viewable ». On force le mappage
    (update_idletasks) puis on tente le grab ; en cas d'échec, on retente
    brièvement via after() jusqu'à ce que la fenêtre soit affichable (ou qu'elle
    disparaisse). StyledDialog/RemoteFolderPicker n'en ont pas besoin (ils font
    déjà withdraw→deiconify→grab) ; ceci couvre les dialogues qui posaient le
    grab juste après transient(), avant tout cycle d'événements. Non bloquant."""
    try:
        win.update_idletasks()
    except tk.TclError:
        return

    def _try(n=0):
        try:
            if not win.winfo_exists():
                return
            win.grab_set()
        except tk.TclError:
            if n < 20:
                win.after(50, lambda: _try(n + 1))
    _try()


def install_ui_pump(widget, interval=50):
    """Canal fil-secondaire → fil PRINCIPAL pour les mises à jour d'interface.

    Les threads appellent widget._ui(fn) pour faire exécuter un callable SANS
    argument sur le fil principal : fn est enfilé dans une queue.Queue (sûr
    depuis n'importe quel fil), qu'un scrutateur after() draine et exécute côté
    principal — chaque fn gardé par winfo_exists + try/except. Remplace les
    appels « after » émis depuis un thread : after() n'est pas officiellement
    thread-safe. Généralise le motif file+scrutateur déjà en place pour la sonde
    CLI et pour _pump_output. Le scrutateur cesse de se reprogrammer dès que la
    fenêtre disparaît (aucune boucle after() orpheline)."""
    q = queue.Queue()
    widget._ui_q = q
    widget._ui = q.put                        # widget._ui(fn) enfile fn (sûr tout fil)

    def _pump():
        try:
            if not widget.winfo_exists():
                return                        # fenêtre détruite : plus de reprogrammation
        except tk.TclError:
            return
        while True:
            try:
                fn = q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except tk.TclError:
                pass                          # fenêtre en cours de destruction : sans gravité
            except Exception:
                import traceback as _tb
                _tb.print_exc()               # un vrai bug reste visible sans tuer le scrutateur
        try:
            widget.after(interval, _pump)
        except tk.TclError:
            pass
    widget.after(interval, _pump)


class StyledDialog(tk.Toplevel):
    """Boîte de dialogue sur mesure, cohérente avec l'identité visuelle.

    Bande de couleur supérieure (accent selon le type) + pictogramme, titre,
    message en police propre (sans gras systématique), et un ou deux boutons.
    Retourne True/False (pour les confirmations) ou True (simple acquittement)
    via l'attribut .result après fermeture.
    """

    def __init__(self, parent, message, kind="info", title=None,
                 ok_text="OK", cancel_text=None,
                 checkbox_text=None, checkbox_default=False,
                 command=None, alt_text=None):
        super().__init__(parent)
        # CACHÉE pendant la construction : un Toplevel devient visible dès sa
        # création, à la position par défaut du gestionnaire de fenêtres, PUIS
        # le centrage le déplace — d'où le « saut » visible à chaque ouverture
        # (défaut présent depuis l'origine). On construit fenêtre retirée, on
        # calcule la position, et on la révèle DÉJÀ en place.
        self.withdraw()
        spec = DLG_KINDS.get(kind, DLG_KINDS["info"])
        self.result = False
        # Case à cocher optionnelle (ex. « vider aussi le Drive »). Sa valeur au
        # moment du OK est exposée via self.checkbox_value.
        self.checkbox_value = bool(checkbox_default)
        self._cb_var = tk.BooleanVar(value=bool(checkbox_default)) if checkbox_text else None
        self.configure(bg=DLG_BG)
        self.title(title or spec["title"])
        self.resizable(False, False)
        self.transient(parent)

        # Bande d'accent supérieure avec pictogramme + titre.
        # Hauteur NON figée : le titre passe à la ligne au lieu d'être rogné.
        # Les aides prennent pour titre le libellé de leur réglage (« Aide —
        # Nombre minimal d'éléments dans un dossier ») : avec une bande de
        # hauteur fixe, le texte débordait de la largeur de la boîte et Tk en
        # coupait les deux bouts. La largeur de retour (400 px) tient dans
        # celle du corps (420 px + marges), donc la boîte ne s'élargit pas.
        band = tk.Frame(self, bg=spec["accent"])
        band.pack(side="top", fill="x")
        tk.Label(band, text=spec["glyph"], bg=spec["accent"], fg="white",
                 font=("DejaVu Sans", 20, "bold")).pack(
                     side="left", anchor="n", padx=(16, 8), pady=(8, 8))
        tk.Label(band, text=title or spec["title"], bg=spec["accent"], fg="white",
                 font=("DejaVu Sans", 13), justify="left", wraplength=400,
                 anchor="w").pack(side="left", fill="x", pady=(13, 13))

        def on_ok():
            self.result = True
            if self._cb_var is not None:
                self.checkbox_value = bool(self._cb_var.get())
            self.destroy()

        def on_cancel():
            self.result = False
            self.destroy()

        def on_alt():
            # Troisième choix (dlg_choice) : ni le principal, ni l'annulation.
            self.result = "alt"
            self.destroy()

        # IMPORTANT : on réserve la zone des BOUTONS EN PREMIER, ancrée en BAS
        # (side="bottom"), AVANT de placer le corps. Sinon, avec un message long,
        # le corps (expand=True) pousse les boutons hors de la fenêtre non
        # redimensionnable et le bouton de lancement devient invisible (bug connu
        # de la confirmation « Propager suppressions »). En réservant le bas
        # d'abord, les boutons sont toujours visibles quelle que soit la longueur
        # du message.
        btns = tk.Frame(self, bg=DLG_BG, padx=22, pady=12)
        btns.pack(side="bottom", fill="x")

        # Bouton principal (accent), à droite.
        ok_btn = tk.Button(btns, text=ok_text, command=on_ok,
                           bg=spec["accent"], fg="white",
                           activebackground=spec["accent"], activeforeground="white",
                           font=("DejaVu Sans", 10), relief="flat",
                           padx=18, pady=6, cursor="hand2", bd=0)
        ok_btn.pack(side="right")

        if cancel_text:
            cancel_btn = tk.Button(btns, text=cancel_text, command=on_cancel,
                                   bg="#e8e8ef", fg=DLG_TEXT,
                                   activebackground="#dadae5", activeforeground=DLG_TEXT,
                                   font=("DejaVu Sans", 10), relief="flat",
                                   padx=18, pady=6, cursor="hand2", bd=0)
            cancel_btn.pack(side="right", padx=(0, 8))
        if alt_text:
            # Entre le bouton principal et l'annulation : empaqueté juste
            # après le principal (side="right"), il se place à sa gauche, et
            # l'annulation reste la plus à gauche.
            alt_btn = tk.Button(btns, text=alt_text, command=on_alt,
                                bg="#e8e8ef", fg=DLG_TEXT,
                                activebackground="#dadae5",
                                activeforeground=DLG_TEXT,
                                font=("DejaVu Sans", 10), relief="flat",
                                padx=18, pady=6, cursor="hand2", bd=0)
            alt_btn.pack(side="right", padx=(0, 8), after=ok_btn)

        # Corps : le message. Placé APRÈS les boutons, il occupe l'espace restant
        # entre la bande et la zone de boutons (déjà réservée en bas).
        #
        # Le corps vit dans un CANEVAS pour pouvoir DÉFILER. Réserver le bas
        # (ci-dessus) garantissait déjà que les boutons ne sortent pas de la
        # fenêtre ; ça ne garantissait pas que la FENÊTRE tienne dans l'écran.
        # Un message assez long faisait grandir la boîte au-delà de la hauteur
        # disponible, et le bouton partait sous le bord de l'écran. Mesuré le
        # 25 septembre 2026 sous Xvfb en 1024×600 : la confirmation « Propager
        # les suppressions » faisait déjà 695 px — donc son bouton était hors
        # champ sur l'écran le plus petit du parc, sur l'action la plus
        # destructive de l'application. Le défaut était antérieur ; il attendait
        # seulement un message assez long pour se voir.
        #
        # La barre de défilement n'apparaît QUE si elle sert (voir plus bas) :
        # une boîte courte reste exactement ce qu'elle était.
        outer = tk.Frame(self, bg=DLG_BG)
        outer.pack(side="top", fill="both", expand=True)
        self._canvas = tk.Canvas(outer, bg=DLG_BG, highlightthickness=0, bd=0)
        self._vsb = tk.Scrollbar(outer, orient="vertical",
                                 command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vsb.set)
        self._canvas.pack(side="left", fill="both", expand=True)
        body = tk.Frame(self._canvas, bg=DLG_BG, padx=22, pady=18)
        self._body_id = self._canvas.create_window((0, 0), window=body,
                                                   anchor="nw")
        tk.Label(body, text=message, bg=DLG_BG, fg=DLG_TEXT,
                 font=("DejaVu Sans", 10), justify="left", wraplength=420,
                 anchor="w").pack(anchor="w")

        # Bloc COMMANDE COPIABLE (optionnel) : champ sélectionnable en lecture
        # seule (police monospace) + bouton « Copier » qui met la commande dans
        # le presse-papier. Évite à l'utilisateur de retaper une commande shell.
        if command:
            cmd_frame = tk.Frame(body, bg=DLG_BG)
            cmd_frame.pack(anchor="w", fill="x", pady=(12, 0))
            cmd_entry = tk.Entry(cmd_frame, font=("DejaVu Sans Mono", 9),
                                 relief="solid", bd=1, readonlybackground="#f4f4f8",
                                 fg=DLG_TEXT)
            cmd_entry.insert(0, command)
            cmd_entry.configure(state="readonly")
            cmd_entry.pack(side="left", fill="x", expand=True, ipady=3)

            def copy_cmd(_c=command, _e=cmd_entry):
                try:
                    self.clipboard_clear()
                    self.clipboard_append(_c)
                    copy_btn.configure(text=_("Copied ✓"))
                    # Le rétablissement différé peut arriver APRÈS la fermeture du
                    # dialogue (copie puis OK en < 1,5 s) : un after n'est pas
                    # annulé à la destruction du widget -> on garde contre TclError.
                    def _reset_copy():
                        try:
                            copy_btn.configure(text=_("Copy"))
                        except tk.TclError:
                            pass
                    self.after(1500, _reset_copy)
                except Exception:
                    pass
            copy_btn = tk.Button(cmd_frame, text=_("Copy"), command=copy_cmd,
                                 bg="#e8e8ef", fg=DLG_TEXT,
                                 activebackground="#dadae5", activeforeground=DLG_TEXT,
                                 font=("DejaVu Sans", 9), relief="flat",
                                 padx=12, pady=3, cursor="hand2", bd=0)
            copy_btn.pack(side="left", padx=(8, 0))

        if checkbox_text:
            tk.Checkbutton(body, text=checkbox_text, variable=self._cb_var,
                           bg=DLG_BG, fg=DLG_TEXT, activebackground=DLG_BG,
                           font=("DejaVu Sans", 10), anchor="w",
                           selectcolor=DLG_BG, cursor="hand2").pack(
                               anchor="w", pady=(12, 0))

        # Raccourcis clavier : Entrée = OK, Échap = Annuler/Fermer.
        self.bind("<Return>", lambda e: on_ok())
        self.bind("<Escape>", lambda e: on_cancel())
        ok_btn.focus_set()

        # Centrer sur le parent PENDANT que la fenêtre est retirée, puis la
        # révéler déjà en place. wait_visibility avant grab_set : un grab sur
        # une fenêtre pas encore affichée échoue (« window not viewable »).
        self.update_idletasks()
        # Largeur minimale : la bande d'accent (pictogramme + titre) est plus
        # large qu'un message court. Sans plancher, la fenêtre se dimensionne sur
        # le message et le titre déborde/se chevauche (constaté avec « Pas encore
        # testé. »). On garantit au moins de quoi afficher la bande entière.
        try:
            # Plancher plus large si une commande copiable est affichée (les
            # commandes shell sont longues et ne doivent pas être tronquées).
            floor = 560 if command else 380
            corps_l = body.winfo_reqwidth()
            corps_h = body.winfo_reqheight()
            fixe_h = band.winfo_reqheight() + btns.winfo_reqheight()
            # Plafond : 90 % de l'écran, comme les autres fenêtres du projet.
            # Au-delà, ce n'est pas la fenêtre qui grandit — c'est le contenu
            # qui défile, et les boutons restent visibles.
            plafond = int(self.winfo_screenheight() * 0.90)
            voulue_h = fixe_h + corps_h
            defile = voulue_h > plafond
            finale_h = min(voulue_h, plafond)
            visible_h = max(finale_h - fixe_h, 1)

            # Les boutons comptent aussi : trois boutons aux libellés longs
            # dépassent la largeur du message.
            finale_l = max(corps_l, floor, btns.winfo_reqwidth())
            if defile:
                self._vsb.pack(side="right", fill="y")
                finale_l += self._vsb.winfo_reqwidth()
            # Le corps garde SA largeur ; seule la hauteur visible est réduite.
            self._canvas.configure(width=max(corps_l, floor), height=visible_h,
                                   scrollregion=(0, 0, corps_l, corps_h))
            self._canvas.itemconfigure(self._body_id,
                                       width=max(corps_l, floor))
            if defile:
                # Molette : sans elle, une boîte qui défile ne se lirait qu'à la
                # barre, ce que personne ne pense à faire sur une boîte de
                # message. Boutons 4/5 = molette sous X11.
                def _molette(ev, c=self._canvas):
                    pas = -1 if getattr(ev, "num", 0) == 4 or getattr(ev, "delta", 0) > 0 else 1
                    c.yview_scroll(pas, "units")
                for sequence in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
                    self.bind_all(sequence, _molette)
                self.bind("<Destroy>", lambda e: [
                    self.unbind_all(s) for s in
                    ("<Button-4>", "<Button-5>", "<MouseWheel>")], add="+")
            self.minsize(finale_l, finale_h)
            self.geometry(f"{finale_l}x{finale_h}")
            self._taille = (finale_l, finale_h)
        except Exception:
            self._taille = None
        self._center_on(parent)
        self.deiconify()
        try:
            self.wait_visibility()
        except tk.TclError:
            pass
        self.grab_set()
        self.wait_window()

    def _center_on(self, parent):
        try:
            pw, ph = parent.winfo_width(), parent.winfo_height()
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            # winfo_width d'une fenêtre RETIRÉE vaut 1 : on mesure la taille
            # DEMANDÉE (reqwidth/reqheight), fiable avant affichage.
            taille = getattr(self, "_taille", None)
            if taille:
                w, h = taille
            else:
                w = max(self.winfo_width(), self.winfo_reqwidth())
                h = max(self.winfo_height(), self.winfo_reqheight())
            x = px + (pw - w) // 2
            y = py + (ph - h) // 3
            # BORNER AUX DEUX BOUTS. L'ancien code ne corrigeait que les
            # coordonnées négatives : une boîte placée trop bas sortait par le
            # bas de l'écran sans que rien ne la retienne. On la ramène donc
            # aussi vers le haut si son bord inférieur dépasserait — même
            # principe que le dimensionnement résolution-conscient des autres
            # fenêtres du projet.
            x = max(0, min(x, self.winfo_screenwidth() - w))
            y = max(0, min(y, self.winfo_screenheight() - h))
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass


def dlg_info(parent, message, title=None, command=None):
    StyledDialog(parent, message, kind="info", title=title, command=command)


def dlg_error(parent, message, title=None, command=None):
    StyledDialog(parent, message, kind="error", title=title, command=command)


def dlg_warning(parent, message, title=None, command=None):
    StyledDialog(parent, message, kind="warning", title=title, command=command)


def dlg_success(parent, message, title=None, command=None):
    StyledDialog(parent, message, kind="success", title=title, command=command)


def dlg_confirm(parent, message, title=None, kind="question",
                ok_text=_("Yes"), cancel_text=_("Cancel")):
    """Confirmation Oui/Annuler. Retourne True si l'utilisateur confirme."""
    d = StyledDialog(parent, message, kind=kind, title=title,
                     ok_text=ok_text, cancel_text=cancel_text)
    return d.result


def dlg_choice(parent, message, title=None, kind="warning", ok_text=_("Yes"),
               alt_text=None, cancel_text=_("Cancel")):
    """Trois choix : "ok" (bouton principal), "alt" (le deuxième) ou None
    (annulation, Échap, fermeture de la fenêtre)."""
    d = StyledDialog(parent, message, kind=kind, title=title, ok_text=ok_text,
                     cancel_text=cancel_text, alt_text=alt_text)
    if d.result == "alt":
        return "alt"
    return "ok" if d.result is True else None


def dlg_confirm_checkbox(parent, message, checkbox_text, title=None,
                         kind="question", ok_text=_("Yes"), cancel_text=_("Cancel"),
                         checkbox_default=False):
    """Confirmation Oui/Annuler AVEC une case à cocher (ex. option de vidage).
    Retourne (confirmé: bool, case_cochée: bool)."""
    d = StyledDialog(parent, message, kind=kind, title=title,
                     ok_text=ok_text, cancel_text=cancel_text,
                     checkbox_text=checkbox_text, checkbox_default=checkbox_default)
    return d.result, d.checkbox_value



# Icône de la fenêtre (barre des tâches, Alt+Tab).
# Doit être un PNG nommé « icone.png », placé dans le MÊME dossier que ce script
# (c.-à-d. ~/Logiciels/Proton-drive/icone.png). Chaque utilisateur
# y dépose l'image de son choix sous ce nom — aucune modification du code requise.
# Si le fichier est absent, l'application démarre quand même, sans icône perso.
WINDOW_ICON_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "icone.png"
)

# Dossier où vit l'application — point de départ par défaut des sélecteurs de
# fichiers (c'est là que sont rangés les mappings-*.json), ET base de résolution
# des autres emplacements ci-dessous (dérivés de __file__, jamais recopiés en
# dur — installer le dossier entier ailleurs fonctionne sans rien reconfigurer).
APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Emplacements par défaut. Le binaire CLI suit paths.resolve_cli
# (variable d'environnement, puis réglage persistant, puis binaire exécutable
# à côté des scripts, puis PATH). Les deux autres se déduisent simplement
# d'APP_DIR (pas un réglage distinct — c'est toujours « à côté de ce fichier »).
# 1.25.2 — RÉSOLU À L'USAGE, plus figé à l'import. Le GUI reste ouvert des
# heures ; une constante calculée au démarrage ignorait tout chemin modifié
# depuis la fenêtre Configuration, DANS LES DEUX SENS — ni la panne ni la
# réparation n'étaient vues avant un redémarrage. Et le chemin figé était imposé
# au moteur par la variable d'environnement PROTON_DRIVE_CLI, qui est
# PRIORITAIRE sur le réglage : l'utilisateur corrigeait son chemin, le GUI
# continuait d'imposer l'ancien. Constaté le 2 octobre 2026.
def cli_path():
    """Chemin du binaire CLI, relu à chaque appel (voir la note ci-dessus)."""
    if _HAS_CONFIG:
        return appconfig.resolve_proton_cli()
    try:
        import paths
        return paths.resolve_cli(APP_DIR, None)
    except ImportError:
        return os.path.join(APP_DIR, "proton-drive")
DEFAULT_ENGINE = os.path.join(APP_DIR, "proton_sync.py")
DEFAULT_LOG_DIR = os.path.join(APP_DIR, "logs")

# Cadence de vérification d'une mise à jour du code (éditeur ouvert).
CODE_UPDATE_TICK_MS = 10000


# ============================================================
#  Sélecteurs de fichiers (zenity natif GTK -> repli Tk)
# ============================================================
# Le sélecteur intégré de Tk est en colonnes horizontales avec ascenseur
# horizontal, jugé désagréable. On privilégie donc zenity (vrai sélecteur GTK
# vertical, avec favoris et navigation NFS), avec repli sur filedialog Tk si
# zenity est absent (autre machine). L'API reste la même quel que soit le moteur.
import shutil

_ZENITY = shutil.which("zenity")


def _zenity_run(args):
    """Lance zenity avec les arguments donnés. Retourne le chemin choisi (str)
    ou None si annulé/erreur. L'environnement de locale est ajusté pour que
    l'interface PROPRE de zenity (calendrier, jours, mois, boutons) suive la
    langue choisie dans le GUI et non celle du système."""
    env = i18n.subprocess_env() if _HAS_I18N else None
    try:
        r = subprocess.run([_ZENITY] + args, capture_output=True, text=True,
                           env=env)
    except Exception:
        return None
    if r.returncode != 0:
        return None  # annulé par l'utilisateur
    out = r.stdout.strip()
    return out or None


def pick_open_file(parent=None, title=_("Open a mappings file"),
                   initialdir=None, json_only=True):
    """Sélecteur d'ouverture de fichier. zenity si dispo, sinon Tk."""
    initialdir = initialdir or APP_DIR
    if _ZENITY:
        args = ["--file-selection", "--title", title,
                # --filename définit le dossier de départ (slash final = dossier)
                "--filename", initialdir.rstrip("/") + "/"]
        if json_only:
            args += ["--file-filter", "JSON | *.json",
                     "--file-filter", _("All files") + " | *"]
        return _zenity_run(args)
    # Repli Tk
    filetypes = [("JSON", "*.json"), (_("All files"), "*.*")] if json_only \
        else [(_("All files"), "*.*")]
    return filedialog.askopenfilename(title=title, filetypes=filetypes,
                                      initialdir=initialdir) or None


def pick_save_file(parent=None, title=_("Save the mappings file"),
                   initialdir=None, initialfile="mappings.json"):
    """Sélecteur d'enregistrement. zenity si dispo, sinon Tk."""
    initialdir = initialdir or APP_DIR
    if _ZENITY:
        start = os.path.join(initialdir, initialfile)
        args = ["--file-selection", "--save", "--confirm-overwrite",
                "--title", title, "--filename", start,
                "--file-filter", "JSON | *.json",
                "--file-filter", _("All files") + " | *"]
        path = _zenity_run(args)
        # S'assurer de l'extension .json si l'utilisateur ne l'a pas mise. B6 :
        # zenity a bien --confirm-overwrite, mais il confirme le nom SAISI. Si on
        # ajoute « .json » APRÈS coup, un « X.json » déjà présent pouvait être
        # écrasé sans confirmation quand l'utilisateur tapait « X ». On reconfirme
        # donc explicitement quand cet ajout d'extension vise un fichier existant.
        if path and not path.lower().endswith(".json"):
            path += ".json"
            if os.path.exists(path):
                if not dlg_confirm(
                        parent,
                        _("The file “{f}” already exists. Replace it?").format(
                            f=os.path.basename(path)),
                        title=_("Confirm"), kind="warning",
                        ok_text=_("Replace"), cancel_text=_("Cancel")):
                    return None
        return path
    return filedialog.asksaveasfilename(
        title=title, defaultextension=".json",
        filetypes=[("JSON", "*.json")], initialdir=initialdir,
        initialfile=initialfile) or None


def pick_move_target(parent=None, title=None, initialdir=None):
    """Sélecteur pour la DESTINATION d'un transfert de mapping : le fichier peut
    être EXISTANT (on y ajoute le mapping) ou NOUVEAU (on le crée). On n'utilise
    donc PAS --confirm-overwrite : choisir un fichier existant ne l'« écrase »
    pas, on lui ajoute une entrée — le message « le fichier existe, remplacer ? »
    du sélecteur d'enregistrement serait trompeur ici. zenity si dispo, sinon Tk."""
    title = title or _("Move to which mappings file?")
    initialdir = initialdir or APP_DIR
    if _ZENITY:
        start = os.path.join(initialdir, "mappings.json")
        args = ["--file-selection", "--save",   # --save autorise un nom nouveau…
                "--title", title, "--filename", start,          # …SANS confirm-overwrite
                "--file-filter", "JSON | *.json",
                "--file-filter", _("All files") + " | *"]
        path = _zenity_run(args)
        if path and not path.lower().endswith(".json"):
            path += ".json"
        return path
    # Tk : asksaveasfilename avec confirmoverwrite=False (permet existant ou neuf,
    # sans dialogue d'écrasement).
    return filedialog.asksaveasfilename(
        title=title, defaultextension=".json",
        filetypes=[("JSON", "*.json")], initialdir=initialdir,
        initialfile="mappings.json", confirmoverwrite=False) or None


def pick_directory(parent=None, title=_("Choose a source folder"), initialdir=None):
    """Sélecteur de dossier. zenity si dispo, sinon Tk."""
    initialdir = initialdir or "/media"
    if _ZENITY:
        args = ["--file-selection", "--directory", "--title", title,
                "--filename", initialdir.rstrip("/") + "/"]
        return _zenity_run(args)
    return filedialog.askdirectory(title=title, initialdir=initialdir) or None


# Explications des options, affichées via le bouton « ? » à côté de chaque case.
OPTION_HELP = {
    "dry-run": _(
        "Test mode (--dry-run)\n\n"
        "Shows what would be done — which files would be sent — WITHOUT "
        "transferring anything and WITHOUT touching the cache.\n\n"
        "Ideal to check what the sync would do before running it for real."
    ),
    "verify-hash": _(
        "Content verification (--verify-hash)\n\n"
        "A normal pass already compares the content (SHA1 fingerprint) of "
        "every file whose date changed while its size did not. This option "
        "extends the comparison to ALL files of equal size, without trusting "
        "what the previous pass recorded — the only way to catch a change "
        "that kept both the size and the date (e.g. a rewritten music "
        "tag).\n\n"
        "SLOWER: reads every file in full. Also ignores the cache.\n"
        "Run it once after updating from an older version, then keep it for "
        "an occasional check (e.g. once a month), not for daily use.\n\n"
        "In the mapping table, the “Ready” column shows ✅✅ once a mapping's "
        "content has been checked by SHA1; select its row to see the date in "
        "the status bar. A new mapping gets it after its first pass, which "
        "already compares the content. A single ✅ means no check is on "
        "record: on a mapping created before version 1.17.0, run this option "
        "once to be sure that every file on Proton matches.\n\n"
        "On a two-way mapping, this option runs the full check: the whole "
        "Proton side is read again and every file is compared by SHA1 with "
        "its last sync. Priming a two-way mapping does the same, so it shows "
        "✅✅ as soon as it is primed."
    ),
    "verbose": _(
        "Detailed mode\n\n"
        "Shows the RAW output of the engine: every file examined (unchanged, "
        "uploaded, renamed…), cache skips (“cache valid”), and transfer "
        "summaries — instead of the condensed view (one line per folder as "
        "it is scanned, plus status/error lines only).\n\n"
        "This is a VIEW control: it applies to everything shown here — manual "
        "runs, priming and reset alike.\n\n"
        "Useful to see exactly what happens inside a folder (e.g. to check "
        "why a file failed), but the output is much longer. Changing it "
        "affects what is displayed from then on, not the lines already "
        "shown.\n\n"
        "TIP: combine with “❗ Errors only” to see just the problems within "
        "a detailed run, without scrolling through everything."
    ),
    "delete": _(
        "Propagate deletions (--delete)\n\n"
        "This box only affects the MANUAL “▶ Run sync” button. Priming and "
        "Reset ignore it: they always follow each mapping's own configuration "
        "(its trash field).\n\n"
        "MASTER SWITCH for a manual run. Without this box, a manual sync is "
        "purely additive: it sends, but never erases anything, on either side "
        "— even for mappings set to mirror. With this box, every mapping that "
        "has “Allow deletion” (set in Edit) propagates deletions: what is on "
        "Proton but was deleted locally goes to the Proton trash; for a two-way "
        "mapping, what was deleted on Proton is also deleted here.\n\n"
        "Nothing is deleted for good: what is deleted stays in the Proton "
        "trash, recoverable until you empty it. A file you MODIFIED also "
        "sends its previous version to the trash: the Proton CLI imposes it. "
        "On a working folder the trash therefore fills up with intermediate "
        "versions — empty it yourself, or set the mapping to keep revisions "
        "instead.\n\n"
        "A safety check first verifies that the source is healthy (NAS "
        "mount alive); when in doubt, deletions for that mapping are "
        "disabled and only uploads happen.\n\n"
        "TIP: run “Test (dry-run)” first to see what would be deleted, "
        "without erasing anything."
    ),
}

# Textes d'aide (« ? ») pour le dialogue Configuration — niveau non-programmeur,
# même mécanisme que OPTION_HELP (un bouton « ? » par réglage).
CONFIG_HELP = {
    "nas-enabled": _(
        "Use a NAS\n\n"
        "Turn this ON if your files come from a NAS (a network storage box) "
        "mounted on this computer, in addition to — or instead of — purely "
        "local folders.\n\n"
        "Turn it OFF if this computer only backs up its own local folders, "
        "with no NAS at all. When off, the app never tries to reach a NAS — "
        "no more waiting, no more messages about a missing network drive.\n\n"
        "Changing this takes effect the next time you restart this window "
        "and the background services."
    ),
    "nas-mount-path": _(
        "NAS mount point\n\n"
        "The folder on THIS computer where the NAS's shared configuration "
        "and marker queue appear — not your NAS document folders themselves, "
        "just the small technical folder used to talk to the NAS watcher.\n\n"
        "Leave the default unless you know your NAS is mounted at a "
        "different location. Only used when “Use a NAS” is turned on."
    ),
    "nas-path-map": _(
        "NAS data-path correspondence\n\n"
        "Only needed if the NAS sees your DATA folders under different paths "
        "than this computer does — typically on a Synology/QNAP, where the NAS "
        "uses /volume1/… internally while this machine mounts the same folders "
        "under /media/nas1/… (or similar).\n\n"
        "Your mappings always use THIS computer's paths (left column). The "
        "watcher, running on the NAS, uses the right column to find those same "
        "folders on the NAS side. Add one row per volume.\n\n"
        "This is NOT the technical mount point above — it is the correspondence "
        "for your actual data folders. Leave the table EMPTY if the NAS and this "
        "computer use identical paths (the usual case for a Linux NAS mounted "
        "the same way). The table is pushed to the NAS with your configuration."
    ),
    "rename-ext-enabled": _(
        "Fix uppercase extensions\n\n"
        "Proton Drive can fail to show a thumbnail, preview or correct icon "
        "for a file whose extension is written in UPPERCASE (e.g. "
        "“PHOTO.JPG” instead of “photo.jpg”) — even though the file itself "
        "is perfectly fine.\n\n"
        "When this is on, the app automatically renames such files on your "
        "computer (only the extension, never the name) so Proton Drive "
        "recognizes them correctly. Every rename is written to a log file, "
        "and the app never overwrites another file by mistake (see the "
        "suffix setting below).\n\n"
        "Turn this off only if you have a specific reason to keep uppercase "
        "extensions exactly as they are."
    ),
    "rename-ext-suffix": _(
        "Suffix used to avoid overwriting\n\n"
        "If fixing an extension would create a file that already exists "
        "(e.g. renaming “DOC.PDF” to “doc.pdf” when a different “doc.pdf” is "
        "already there), the app adds this short piece of text to the new "
        "file's name instead of overwriting anything (e.g. "
        "“doc_ProtonEditExt.pdf”).\n\n"
        "You can change this text if you prefer something else, but it "
        "cannot contain / \\ \" ' (characters that would break a file name)."
    ),
    "rename-ext-whitelist": _(
        "Which extensions to fix\n\n"
        "Fixing an extension only helps for files Proton can show a preview "
        "of — photos, videos, music, documents. Renaming a router backup or a "
        "phone settings file changes one of your files without repairing "
        "anything.\n\n"
        "It can even cause a pile-up: if another program (a phone backup app, "
        "for example) recreates the original name every night, a new renamed "
        "copy is added every night, on your disk and on your Drive.\n\n"
        "Separate the extensions with commas. Leave the field empty to fix "
        "every uppercase extension, as older versions did."
    ),
    "cli-stall-minutes": _(
        "Stop a frozen upload\n\n"
        "Proton's CLI can occasionally freeze at the very end of a large "
        "upload, waiting for an answer that never arrives. It would wait "
        "forever, and everything else stays queued behind it.\n\n"
        "After this many minutes without any activity at all, the app stops "
        "it and tries again later. Nothing is lost: the folder is simply "
        "picked up again on the next pass.\n\n"
        "A healthy upload has a quiet final stretch of about a minute and a "
        "half, so five minutes leaves a comfortable margin. Set 0 to never "
        "stop an upload."
    ),
    "cli-stall-max-kills": _(
        "Repeated freezes\n\n"
        "If the same folder freezes over and over, each attempt restarts the "
        "transfer from the beginning, which can waste a lot of bandwidth.\n\n"
        "This setting stops trying after that many freezes in a row and skips "
        "one pass before starting over. The folder is never abandoned — a "
        "backup that quietly stops backing up would be worse than the waste "
        "it avoids.\n\n"
        "Leave 0 to keep retrying every time."
    ),
    "create-thumbnails": _(
        "Create thumbnails when sending\n\n"
        "On by default: when it sends a file it can preview, an image for "
        "example, Proton's CLI also makes a small preview on this computer. "
        "The Proton apps show it in place of the generic icon.\n\n"
        "Unchecked, files are sent without a thumbnail. They are still backed "
        "up in full; only the preview is missing in the Proton apps. The "
        "computer no longer has to make these previews before sending.\n\n"
        "This applies to files sent from now on, and to files sent again "
        "because they changed. Files already on Proton are not touched."
    ),
    "proton-cli-path": _(
        "Path to the Proton Drive CLI\n\n"
        "This app does not include Proton's CLI — you download it separately "
        "from Proton (see the README) and it does the actual talking to your "
        "Drive.\n\n"
        "Leave this empty if you placed the “proton-drive” binary in the same "
        "folder as the app (the simplest setup). Otherwise, put the full path "
        "to the binary here, e.g. /home/me/tools/proton-drive.\n\n"
        "The background services pick up this path too (they are reinstalled "
        "on the next Install/Update). An advanced alternative is the "
        "PROTON_DRIVE_CLI environment variable, which takes priority over this "
        "setting."
    ),
    "nas-identity": _(
        "NAS identity (account name)\n\n"
        "The stable name used on the NAS for YOUR configuration copy and "
        "marker queue (config/mappings-<name>.json and queue/<name>). It "
        "depends neither on your mappings file's name nor on your Proton "
        "account: you can rename files or switch accounts, the NAS side "
        "stays the same.\n\n"
        "It is set automatically the first time: from your existing services "
        "on an upgrade, or a neutral unique name (user1, user2, …) claimed on "
        "the NAS at first use on a fresh install.\n\n"
        "If you change it and the old name exists on the NAS, the app offers "
        "to MIGRATE it (a simple rename — pending markers preserved). "
        "Afterwards, restart the background services so they follow the new "
        "name. Leave the field empty to return to automatic mode."
    ),
    "nas-service-account": _(
        "NAS account running the watcher\n\n"
        "The account on the NAS under which the NAS watcher service runs. When "
        "it is set, “💾 Install / Update” builds the service file "
        "proton-nas-watch.service for that account and puts it next to the "
        "scripts on the NAS, then shows the command to install it there.\n\n"
        "The account must exist on the NAS, be able to read the folders you back "
        "up, and write into the proton-sync folder.\n\n"
        "Leave it empty if you installed the service yourself: nothing is built "
        "and your service file is left alone."
    ),
    "tray-icon": _(
        "Status icon in the system tray\n\n"
        "Shows a small circular double-arrow icon near the clock:\n"
        "  • purple — the background service is running and the Proton "
        "session is fine;\n"
        "  • grey with a red X — the service is running but the Proton "
        "session has expired (sign in again from this window);\n"
        "  • grey — the background service is stopped.\n\n"
        "Left-click opens this editor. The icon starts automatically with "
        "your session. It only reads a small local status file — it never "
        "contacts Proton itself.\n\n"
        "Requires the system packages “python3-gi” and “gir1.2-xapp-1.0” "
        "(already installed on Linux Mint)."
    ),
    "launcher-desktop": _(
        "Desktop shortcut\n\n"
        "Creates a launcher icon on your desktop, in addition to (or instead "
        "of) the applications-menu entry.\n\n"
        "First launch from the desktop: some desktop environments "
        "(e.g. Cinnamon/Mint) mark a new desktop launcher as “untrusted” and "
        "ask you to allow it the first time — right-click the icon and choose "
        "“Allow Launching”. The app tries to mark it trusted for you, but if "
        "the prompt still appears, this one-time step clears it.\n\n"
        "The launcher opens the mappings editor (empty, or directly on the "
        "current mappings file if you chose that option)."
    ),
    "mass-delete-guard": _(
        "Mass-deletion guard\n\n"
        "On for a new installation. An installation updated from an earlier "
        "version keeps it as it was. Turned off, every deletion goes through "
        "as usual: a file you delete on this computer goes to the Proton trash "
        "on the next pass, however many there are.\n\n"
        "When on, it blocks too many deletions at once in a single folder — for "
        "example a folder emptied or deleted by mistake. Nothing is sent to the "
        "trash in that folder.\n\n"
        "Note: the block does not lift by itself, even when the deletion was "
        "intended. Scheduled sync and real-time sync run into it on every pass. "
        "To empty that folder on purpose, start the sync from the main window "
        "(“▶ Run sync”, with “Propagate deletions” checked): when it is blocked, "
        "a window lists the folders concerned and offers “Allow this run”.\n\n"
        "While it is on, keep an eye on syncs that end with failures: a "
        "blocked folder is one of them."
    ),
    "max-delete-min": _(
        "Minimum items in one folder\n\n"
        "The guard only steps in when a folder would lose at least this many "
        "items on Proton AND more than the share set below. Both have to be "
        "true. A deleted folder counts as itself plus everything it held on "
        "Proton.\n\n"
        "With 20, deleting a few files always goes through. Type a whole number, "
        "0 or more; any other value is refused when you save."
    ),
    "max-delete-ratio": _(
        "Share of one folder (%)\n\n"
        "Works with the minimum number: both conditions have to be true. 50 "
        "means “more than half of the items already on Proton in that folder”, "
        "subfolders included.\n\n"
        "Type a whole number from 0 to 100; any other value is refused when you "
        "save. These two numbers apply to every mapping."
    ),
}


class RemoteFolderPicker(tk.Toplevel):
    """Navigateur des dossiers EXISTANTS sur Proton Drive, pour choisir une
    destination de mapping sans la retranscrire à la main (une faute de frappe
    créerait une NOUVELLE arborescence au lieu de rejoindre l'existante).

    - Arbre paresseux depuis la racine « / » : montre TOUTES les racines que le
      CLI expose — dont /my-files et /shared-with-me (les destinations
      partagées en écriture deviennent visibles, donc utilisables).
    - Chaque dossier est listé À L'OUVERTURE de son nœud (un appel CLI par
      dossier, en thread — l'UI ne gèle jamais), avec cache : replier/déplier
      ne re-liste pas.
    - Les appels CLI sont SÉRIALISÉS par le même verrou que les sondes d'auth
      (app._auth_lock) : pas de contention de trousseau avec le reste du GUI.
    - Réutilise get_remote_listing du MOTEUR (import proton_sync) — aucune
      logique de parsing parallèle."""

    _DUMMY = "\x01loading"

    def __init__(self, parent, app, dest_var):
        super().__init__(parent)
        install_ui_pump(self)                # canal fil-secondaire → fil principal
        self.withdraw()                      # anti-saut (même principe que StyledDialog)
        self.app = app
        self.dest_var = dest_var
        self._cache = {}                     # chemin -> [noms de sous-dossiers]
        self.title(_("Choose a destination folder on Proton Drive"))
        self.transient(parent)

        frm = ttk.Frame(self, padding=10)
        frm.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(frm, show="tree", selectmode="browse", height=18)
        ysb = ttk.Scrollbar(frm, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="left", fill="y")

        bottom = ttk.Frame(self, padding=(10, 0, 10, 10))
        bottom.pack(fill="x")
        self.status_var = tk.StringVar(value=_("Loading…"))
        ttk.Label(bottom, textvariable=self.status_var, foreground="#555577",
                  wraplength=430, justify="left").pack(side="left", fill="x", expand=True)
        ttk.Button(bottom, text=_("Cancel"), command=self.destroy).pack(side="right", padx=(4, 0))
        self.choose_btn = ttk.Button(bottom, text=_("Choose this folder"),
                                     command=self._choose, state="disabled")
        self.choose_btn.pack(side="right")

        self.tree.bind("<<TreeviewOpen>>", self._on_open)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda e: self._choose()
                       if str(self.choose_btn.cget("state")) == "normal" else None)

        self.minsize(460, 420)
        self.update_idletasks()
        try:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            self.geometry(f"+{px + 60}+{py + 40}")
        except Exception:
            pass
        self.deiconify()
        try:
            self.wait_visibility()
        except tk.TclError:
            pass
        self.grab_set()

        self._populate("", "/")              # racine, en thread

    # ---- arbre paresseux ----
    def _node_path(self, item):
        return item                          # iid == chemin distant complet

    def _insert_folder(self, parent_item, path, name):
        iid = path
        if self.tree.exists(iid):
            return
        self.tree.insert(parent_item, "end", iid=iid, text=" 📁 " + name)
        # Enfant factice -> le nœud est dépliable ; remplacé au premier dépliage.
        self.tree.insert(iid, "end", iid=iid + self._DUMMY, text=_("Loading…"))

    # Racines PROPOSÉES comme destination (liste blanche, décision de conception) :
    # /my-files (l'espace du compte) et /shared-with-me (dossiers partagés en
    # écriture — l'intérêt même du sélecteur). Les autres contextes sont
    # écartés : /trash et /photos-trash (aucun sens comme destination),
    # /photos, /albums et leurs variantes (mécanique Proton Photos, pas le
    # système de fichiers — notre moteur n'y écrit pas), /devices (sauvegardes
    # des clients officiels), /shared-by-me (simple VUE de ses propres
    # partages : les éléments vivent déjà dans /my-files).
    _ALLOWED_ROOTS = ("/my-files", "/shared-with-me")

    def _list_roots(self):
        """Cas particulier de la racine « / » : le CLI y renvoie une forme
        DIFFÉRENTE — des éléments {"path": "/my-files"} SANS champ name ni type
        (constaté en production). On lit donc « path » directement, et on ne
        retient que la liste blanche. Retourne [(chemin, nom_affiché), ...]."""
        data, _err = _ENGINE.cli_json(["filesystem", "list", "/"])
        roots = []
        for item in data or []:
            p = item.get("path") if isinstance(item, dict) else None
            try:
                p = _ENGINE._unwrap(p)
            except Exception:
                pass
            if isinstance(p, str) and p in self._ALLOWED_ROOTS:
                roots.append((p, p.lstrip("/")))
        return roots

    def _populate(self, item, path):
        """Liste `path` en THREAD (CLI sérialisé par app._auth_lock) puis remplit
        le nœud `item` avec ses sous-dossiers, triés."""
        if path in self._cache:
            self._fill(item, self._cache[path])
            return
        def attempt():
            """Un essai de listage. Retourne (entries, err, ok).

            `ok` distingue « ce dossier est vide » de « je n'ai pas réussi à le
            lire » — les deux donnaient jusqu'ici une liste vide, et l'échec
            s'affichait donc comme « (aucun sous-dossier) », ce qui peut faire
            choisir une mauvaise destination.
            """
            if _ENGINE is None:
                raise RuntimeError("proton_sync.py missing next to the editor")
            with self.app._auth_lock:
                if path == "/":
                    entries = self._list_roots()
                    return entries, None, bool(entries)
                listing = _ENGINE.get_remote_listing(path)
                # Compat : un moteur antérieur renvoie un dict nu, sans « ok ».
                ok = getattr(listing, "ok", True)
                base = path.rstrip("/")
                entries = sorted(
                    ((base + "/" + n, n) for n, i in listing.items()
                     if (i.get("type") or "") == "folder"),
                    key=lambda t: str.casefold(t[1]))
                return entries, None, ok

        def work():
            # Un premier refus est souvent passager (session qui se réveille,
            # réponse réseau perdue). On retente UNE fois avant d'alarmer —
            # même principe que la sonde d'authentification.
            entries, err, ok = [], None, False
            for tentative in (1, 2):
                try:
                    entries, err, ok = attempt()
                except Exception as e:
                    entries, err, ok = [], str(e), False
                if ok and err is None:
                    break
                if tentative == 1:
                    time.sleep(1.5)
            def apply():
                if err is not None or not ok:
                    self.status_var.set(_("Could not list this folder — check the "
                                          "session (⚙ Configuration…) and try again. "
                                          "Expand it again to retry."))
                    return          # surtout : ne PAS mémoriser un échec
                self._cache[path] = entries
                self._fill(item, entries)
            try:
                self._ui(apply)
            except tk.TclError:
                pass                          # fenêtre fermée entre-temps
        threading.Thread(target=work, daemon=True).start()

    def _fill(self, item, entries):
        for child in self.tree.get_children(item):
            if child.endswith(self._DUMMY):
                self.tree.delete(child)
        for full_path, name in entries:
            self._insert_folder(item, full_path, name)
        if item and not entries:
            self.tree.insert(item, "end", iid=item + "\x01empty",
                             text=_("(no subfolder)"))
        if not item:
            self.status_var.set(_("Double-click to open a folder; select the "
                                  "destination, then “Choose this folder”."))

    def _on_open(self, _e):
        item = self.tree.focus()
        if not item or item.endswith(self._DUMMY) or "\x01" in item:
            return
        children = self.tree.get_children(item)
        if len(children) == 1 and children[0].endswith(self._DUMMY):
            self._populate(item, item)

    def _on_select(self, _e):
        item = self.tree.focus()
        ok = bool(item) and "\x01" not in item
        self.choose_btn.config(state="normal" if ok else "disabled")
        if ok:
            self.status_var.set(item)

    def _choose(self):
        item = self.tree.focus()
        if item and "\x01" not in item:
            self.dest_var.set(item)
            self.destroy()


def running_mappings_files():
    """Fichiers de mappings des services en service : planification, puis temps
    réel (None pour un service absent ou désactivé). Même fonction que le
    moteur."""
    try:
        if _HAS_REALTIME:
            return realtime_manager.services_mappings_files()
    except Exception:
        pass
    return [None, None]


def file_in_service(path, running=None):
    """Vrai si `path` est le fichier d'un des services en service."""
    if not path:
        return False
    if running is None:
        running = running_mappings_files()
    here = os.path.realpath(path)
    return any(p and os.path.realpath(p) == here for p in running)


def cross_file_conflicts(path, mappings, global_ex, running=None):
    """Conflits de dossiers d'arrivée entre `mappings` (le fichier `path`, ou
    un fichier pas encore enregistré si `path` est None) et les AUTRES fichiers
    en service. Liste de (i, autre fichier, mapping de l'autre fichier, kind,
    dossier de i, dossier de l'autre). Le même mapping présent des deux côtés
    (même source, même destination, mêmes exclusions effectives) n'en est pas
    un — le moteur applique la même règle."""
    if running is None:
        running = running_mappings_files()
    out = []
    for other in other_running_files(path, running):
        doc = read_mappings_document(other)
        if doc is None:
            continue
        theirs, g_theirs = doc
        for i, j, kind, fi, fj in cross_conflicts(mappings, global_ex or {},
                                                   theirs, g_theirs):
            out.append((i, other, theirs[j], kind, fi, fj))
    return out


def cross_file_conflict_lines(conflicts, mappings):
    """Une entrée lisible par conflit, pour les boîtes de dialogue."""
    lines = []
    for i, other, theirs, kind, fi, fj in conflicts[:10]:
        a = mappings[i].get("source", "?")
        b = theirs.get("source", "?")
        f = os.path.basename(other)
        if kind == "same":
            lines.append(_("  • {a}\n    and {b} (in {f})\n    both arrive in {r}").format(
                a=a, b=b, f=f, r=fi))
        else:
            lines.append(_("  • {a}\n    and {b} (in {f})\n    arrive in {r} and {t}, "
                           "one inside the other").format(a=a, b=b, f=f, r=fi, t=fj))
    text = "\n\n".join(lines)
    if len(conflicts) > 10:
        text += "\n\n  " + _("…and {n} more").format(n=len(conflicts) - 10)
    return text


def twoway_relation_text(a, b, reason, detail=""):
    """Phrase simple pour une des six relations de sync_mapping_conflicts.
    `a` : source du mapping deux sens ; `b` : source de l'autre mapping ;
    `detail` : dossier d'arrivée de l'autre pour les relations « arrival »."""
    if reason == "local-same":
        return _("{a} and {b} use the same local folder").format(a=a, b=b)
    if reason == "local-parent":
        return _("{a} contains the local folder of {b}").format(a=a, b=b)
    if reason == "local-child":
        return _("{a} is inside the local folder of {b}").format(a=a, b=b)
    if reason == "arrival-same":
        return _("{a} and {b} both arrive in {t} on Proton").format(a=a, b=b, t=detail)
    if reason == "arrival-inside":
        return _("{a} arrives inside {t} on Proton, where {b} arrives").format(
            a=a, b=b, t=detail)
    return _("{b} arrives in {t} on Proton, inside the folder of {a}").format(
        a=a, b=b, t=detail)


def twoway_conflict_lines(mappings):
    """Une ligne par mapping deux sens en conflit dans `mappings` (la liste de
    l'éditeur), d'après mapping_keys.sync_mapping_conflicts, la même règle que
    le moteur. Une paire de deux mappings deux sens n'est dite qu'une fois."""
    twoway = [m for m in mappings if sync_mode(m) == "twoway"]
    upload = [m for m in mappings if sync_mode(m) == "upload"]
    lines, seen = [], set()
    for i, (reason, other, detail) in sorted(
            sync_mapping_conflicts(twoway, upload).items()):
        mine = twoway[i]
        pair = frozenset((id(mine), id(other)))
        if pair in seen:
            continue
        seen.add(pair)
        lines.append("⚠ " + twoway_relation_text(
            mine.get("source", "?"), other.get("source", "?"), reason, detail)
            + ". " + _("{a} will not sync until this is fixed.").format(
                a=mine.get("source", "?")))
    return lines


def cross_file_sync_conflicts(path, mappings, running=None):
    """Conflits avec "sync_mappings" de l'AUTRE fichier en service, et de ce
    fichier avec les mappings de l'autre. Liste de (source ici, autre fichier,
    source là-bas, raison, détail, deux_sens_ici). Un mapping deux sens ici
    qui chevauche un mapping de l'autre fichier ne tourne pas ; un envoi ici
    qui chevauche un mapping deux sens de l'autre garde ses suppressions
    retenues (même règle que le moteur)."""
    if running is None:
        running = running_mappings_files()
    twoway = runnable_sync_mappings([m for m in mappings if sync_mode(m) == "twoway"])
    upload = [m for m in mappings if sync_mode(m) == "upload"]
    out = []
    for other in other_running_files(path, running):
        doc = read_mappings_document(other)
        if doc is None:
            continue
        theirs, _g = doc
        theirs_sync = read_sync_mappings(other)
        pool = list(theirs) + runnable_sync_mappings(theirs_sync)
        for t in twoway:
            for o in pool:
                hit = sync_overlap(t, o)
                if hit:
                    out.append((t.get("source", "?"), other, o.get("source", "?"),
                                hit[0], hit[1], True))
                    break
        for i, (t, reason, detail) in upload_sync_holds(upload, theirs_sync).items():
            out.append((upload[i].get("source", "?"), other, t.get("source", "?"),
                        reason, detail, False))
    return out


def cross_file_sync_lines(found):
    """Une ligne ⚠ par conflit de cross_file_sync_conflicts."""
    lines = []
    for here, other, there, reason, detail, here_is_twoway in found[:10]:
        f = os.path.basename(other)
        if here_is_twoway:
            lines.append("⚠ " + twoway_relation_text(here, there + " (" + f + ")",
                                                      reason, detail)
                         + ". " + _("{a} will not sync until this is fixed.").format(a=here))
        else:
            lines.append("⚠ " + twoway_relation_text(there + " (" + f + ")", here,
                                                      reason, detail)
                         + ". " + _("Deletions of {b} are held.").format(b=here))
    if len(found) > 10:
        lines.append(_("…and {n} more").format(n=len(found) - 10))
    return lines


def twoway_move_conflicts(mapping, dest, leaving=None, running=None):
    """Lignes ⛔ des relations qui interdisent de mettre le mapping deux sens
    `mapping` dans le fichier `dest` : les six de sync_mapping_conflicts contre
    les "mappings" et "sync_mappings" de `dest`, puis les mêmes contre les
    AUTRES fichiers en service si `dest` l'est. `leaving` est le fichier que le
    mapping quitte : il y est encore, et ne compte pas contre lui-même."""
    f = os.path.basename(dest)
    src = mapping.get("source", "?")
    doc = read_mappings_document(dest)
    upload = doc[0] if doc else []
    there = runnable_sync_mappings(read_sync_mappings(dest))
    lines = []
    hit = sync_mapping_conflicts([mapping] + there, upload).get(0)
    if hit:
        reason, other, detail = hit
        lines.append("⛔ " + twoway_relation_text(
            src, other.get("source", "?") + " (" + f + ")", reason, detail))
    if running is None:
        running = running_mappings_files()
    if file_in_service(dest, running):
        left = os.path.realpath(leaving) if leaving else None
        running = [None if p and os.path.realpath(p) == left else p
                   for p in running]
        for here, other_file, theirs, reason, detail, _tw in cross_file_sync_conflicts(
                dest, [mapping], running):
            lines.append("⛔ " + twoway_relation_text(
                here, theirs + " (" + os.path.basename(other_file) + ")",
                reason, detail))
    return lines


def confirm_cross_file_install(parent, path, other_service):
    """Avant d'installer `path` pour un service : si l'AUTRE service tourne sur
    un fichier différent et que des mappings des deux arrivent sur Proton dans
    le même dossier (ou l'un dans l'autre), le dire et demander confirmation.
    On n'interdit pas : le moteur retient de toute façon leurs suppressions,
    et l'utilisateur peut vouloir installer pour corriger ensuite. Retourne
    True pour continuer."""
    try:
        doc = read_mappings_document(path)
        if doc is None:
            return True
        maps, g = doc
        found = cross_file_conflicts(path, maps, g, other_service)
    except Exception:
        return True
    if not found:
        return True
    return dlg_confirm(parent, _(
        "The other service uses another mappings file, and on Proton some "
        "mappings of the two files put their content in the same folder, or one "
        "inside the other:\n\n{list}\n\n"
        "Their deletions will not be propagated, so that neither pass sends the "
        "other's files to the trash; their files are still sent. To avoid it, "
        "change the destination of one mapping of each pair, or use the same "
        "mappings file for both services.\n\nInstall anyway?"
        ).format(list=cross_file_conflict_lines(found, maps)),
        title=_("Mappings sharing a Proton folder with the other file"),
        kind="warning", ok_text=_("Install anyway"), cancel_text=_("Cancel"))


def mapping_remote_path(dest_parent, source):
    """Chemin distant RÉELLEMENT écrit par un mapping : `dest_parent/<nom de la
    source>`, exactement comme le calcule le moteur (proton_sync.sync_mapping).

    Cette fonction existe pour les AVERTISSEMENTS. Le champ « Destination » de
    l'interface est un dossier PARENT : parler de « ce dossier de destination »
    dans un avertissement de suppression désigne donc le dossier de quelqu'un
    d'autre tout entier, alors que seul le sous-dossier créé par le mapping est
    concerné. Surestimer la portée finit par rendre l'avertissement inaudible.

    Retourne None si l'un des deux champs est encore vide (saisie en cours) :
    l'appelant affiche alors une formulation générique.
    """
    dest = (dest_parent or "").strip().rstrip("/")
    src = (source or "").strip().rstrip("/")
    if not dest or not src:
        return None
    return dest + "/" + os.path.basename(src)


def destination_overwrite(remote_items, local_entries, exclusions,
                          keep_excluded=None):
    """Ce que le premier passage avec suppressions ferait du contenu DÉJÀ
    présent dans le dossier Proton d'un mapping, au premier niveau seulement.

    `remote_items` : {nom: {"type": ...}} (listing du dossier Proton) ;
    `local_entries` : {nom: True si c'est un dossier} (le dossier local) ;
    `exclusions` : les exclusions effectives du mapping (globales + propres) ;
    `keep_excluded` : celles du mapping quand « garder sur Proton ce qui est
    exclu » est coché, sinon None.

    Même règle que le moteur (sync_folder + delete_orphans) : un nom local exclu
    ne compte pas comme présent ; un nom présent sur Proton et absent en local
    part à la corbeille, sauf s'il est exclu sur CE mapping en mode « garder ».

    Retourne (partants, communs) : les noms qui partiraient à la corbeille
    (un dossier finit par « / », pour qu'on le distingue d'un fichier dans la
    liste affichée), et les sous-dossiers présents des deux côtés, dont le
    contenu n'est pas lu ici (ce qui y manque en local partirait aussi).
    Triés."""
    local_names = {name for name in local_entries
                   if not (exclusions and exclusions.is_excluded(name))}
    leaving, common = [], []
    for name, info in remote_items.items():
        if name in local_names:
            if (info or {}).get("type") == "folder" and local_entries.get(name):
                common.append(name)
            continue
        if keep_excluded is not None and keep_excluded.is_excluded(name):
            continue
        leaving.append(name + "/" if (info or {}).get("type") == "folder"
                       else name)
    return sorted(leaving), sorted(n + "/" for n in common)


def check_destination_content(dest_parent, source, exclusions,
                              keep_excluded=None):
    """Lit UNE fois le dossier Proton du mapping et le dossier local. Lent (un
    appel du CLI, ~4 s) : à appeler dans un fil. Retourne un dict :
      {"state": "absent"}  le dossier Proton n'existe pas encore ;
      {"state": "ok", "remote": chemin, "leaving": [...], "common": [...]} ;
      {"state": "failed", "remote": chemin, "error": texte}."""
    remote = mapping_remote_path(dest_parent, source)
    if remote is None or _ENGINE is None:
        return {"state": "failed", "remote": remote, "error": ""}
    try:
        listing = _ENGINE.get_remote_listing(remote)
        if not listing.ok:
            if _ENGINE._dry_run_folder_is_absent(listing, None, remote):
                return {"state": "absent", "remote": remote}
            return {"state": "failed", "remote": remote,
                    "error": getattr(listing, "error", "") or ""}
        local = {}
        with os.scandir(source) as it:
            for entry in it:
                try:
                    local[entry.name] = entry.is_dir(follow_symlinks=False)
                except OSError:
                    local[entry.name] = False
    except Exception as exc:
        return {"state": "failed", "remote": remote, "error": str(exc)}
    leaving, common = destination_overwrite(listing, local, exclusions,
                                            keep_excluded)
    return {"state": "ok", "remote": remote, "leaving": leaving,
            "common": common}


def _name_lines(names, limit=8):
    """Les noms, un par ligne, en retrait sous la phrase qui les annonce : hors
    du texte, pour qu'ils se voient. Au-delà de `limit`, une
    dernière ligne dit combien d'autres."""
    lines = ["    • " + n for n in names[:limit]]
    if len(names) > limit:
        lines.append("    " + _("… and {n} more").format(n=len(names) - limit))
    return "\n".join(lines)


# Compteurs d'échec du JSON [run-result]. Un résumé n'est une ligne d'erreur
# que si l'un d'eux est non nul. Même liste que RunStats._FAILURES.
# --- editor output filter (no Tk) ---
_EDITOR_STATUS_PREFIXES = ("===", "▶", "⏸", "✓", "✗", "❌", "⚠", "🔑", "🌱", "⟳",
                           "♻", "🗑", "⛔", "📂", "==", "Terminé", "Done", "Erreur",
                           "Error", "Cache", "Global", "▶ Mapping", "  ↪",
                           # 🔍 : en-tête d'une vérification SHA1 (passage long)
                           # et reprise des vérifications d'après les journaux.
                           "🔍",
                           # ℹ : bilan d'un mapping qui n'est pas une erreur mais
                           # doit se voir — ex. les liens symboliques non
                           # envoyés. Sans lui, la ligne restait au journal et
                           # n'apparaissait qu'en mode « Détaillé ».
                           "ℹ")

# Ligne d'un mapping marqué ♻ dans la liste (voir row_tags).
ATTENTION_TAG = "attention"
ATTENTION_BG = "#f6d2d2"
# Ligne d'un mapping dont le dossier Proton a été changé ailleurs que par
# l'application (voir row_tags) : une autre couleur que ♻, pour ne pas
# confondre « dossier absent » et « changé ailleurs ».
CHANGED_TAG = "changed_elsewhere"
CHANGED_BG = "#fff2b3"


def row_tags(symbol, changed=False):
    """Les étiquettes d'une ligne de la liste : colorée tant qu'elle est
    marquée ♻ (dossier Proton disparu, à la corbeille ou déplacé) ; sinon,
    d'une autre couleur tant que des changements faits sur Proton ailleurs que
    par l'application attendent que l'utilisateur les voie."""
    if symbol == "♻":
        return (ATTENTION_TAG,)
    return (CHANGED_TAG,) if changed else ()


def mapping_remote_root(mapping):
    """Le dossier Proton d'un mapping dossier."""
    return ((mapping.get("dest_parent") or "").rstrip("/") + "/"
            + os.path.basename(os.path.normpath(mapping.get("source") or "")))

_EDITOR_FAILURE_COUNTERS = (
    "files_failed",
    "folders_listing_failed",
    "folders_unreadable",
    "folders_permission_denied",
    "folders_stall_skipped",
    "trash_failed",
    "deletions_refused",
    "sources_missing",
    "destinations_missing",
)


def line_is_status(stripped):
    """Ligne d'orchestration affichée dans la vue par défaut.

    Les mots « error » / « erreur » ne sont pas « failed » : le résumé du
    moteur contient « failed » et ne doit pas passer pour une ligne de statut."""
    if stripped.startswith(_EDITOR_STATUS_PREFIXES):
        return True
    low = stripped.lower()
    return ("mapping " in low and "/" in stripped and "=>" in stripped) \
        or "error" in low or "erreur" in low or "❌" in stripped


def line_is_error(stripped):
    """Ligne d'erreur pour « ❗ Erreurs seules ».

    Les glyphes ❌ ⛔ ⚠ marquent toujours une erreur, où qu'ils soient (ils ne
    figurent jamais dans un nom de fichier légitime). Les mots-clés (error /
    erreur / échec / failed) ne sont cherchés que dans le préfixe — avant le
    premier « / » ET avant le premier « : » — pour ne pas attraper un fichier
    dont le nom les contient. Le « : » couvre les lignes qui ne donnent que le
    NOM du fichier, sans chemin : « (taille identique, contenu vérifié par
    SHA1 — identique : Erreurs-2024.txt) » était retenue à tort."""
    if not stripped:
        return False
    if any(g in stripped for g in ("❌", "⛔", "⚠")):
        return True
    head = stripped.split("/", 1)[0].split(":", 1)[0].lower()
    return ("erreur" in head or "error" in head
            or "échec" in head or "echec" in head or "failed" in head)


def _run_result_has_failures(line):
    """True si le JSON [run-result] a au moins un compteur d'échec non nul."""
    raw = line.strip()
    prefix = "[run-result] "
    if not raw.startswith(prefix):
        return False
    try:
        payload = json.loads(raw[len(prefix):])
    except (ValueError, TypeError):
        return False
    if not isinstance(payload, dict):
        return False
    for name in _EDITOR_FAILURE_COUNTERS:
        try:
            if int(payload.get(name) or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _hold_for_summary(line, verbose, errors_only):
    """True si la ligne doit attendre la suivante avant d'être affichée.

    Le résumé est la ligne juste avant [run-result]. On ne retient pas une
    ligne de statut ni une erreur à glyphe : le balayage reste immédiat.
    « Erreurs seules » prime sur « Détaillé » : les deux cochées ensemble
    retiennent le résumé comme « Erreurs seules » seul."""
    if verbose and not errors_only:
        return False
    stripped = line.strip()
    if not stripped or stripped.startswith("[run-result]"):
        return False
    if any(g in stripped for g in ("❌", "⛔", "⚠")):
        return False
    if not errors_only and line_is_status(stripped):
        return False
    return True


def _ordinary_visible(line, verbose, errors_only):
    """Filtre historique, sans le cas particulier du résumé.

    « Erreurs seules » prime sur « Détaillé ». « Détaillé » seul est le flux
    brut, lignes vides comprises, moins [run-result]."""
    stripped = line.strip()
    if stripped.startswith("[run-result]"):
        return False
    if errors_only:
        return line_is_error(stripped)
    if verbose:
        return True
    if not stripped:
        return False
    return line_is_status(stripped)


def editor_output_step(pending, line, verbose, errors_only):
    """Une ligne du moteur. Retourne (ligne retenue, lignes à afficher).

    [run-result] n'est jamais affiché. La ligne retenue d'avant (le résumé)
    l'est dans la vue par défaut et en erreurs seules seulement si un compteur
    d'échec est non nul."""
    if line.strip().startswith("[run-result]"):
        shown = []
        if pending is not None and _run_result_has_failures(line):
            shown.append(pending)
        elif pending is not None and verbose and not errors_only:
            shown.append(pending)
        return None, shown
    shown = []
    if pending is not None and _ordinary_visible(pending, verbose, errors_only):
        shown.append(pending)
    if _hold_for_summary(line, verbose, errors_only):
        return line, shown
    if _ordinary_visible(line, verbose, errors_only):
        shown.append(line)
    return None, shown


def visible_editor_lines(lines, verbose=False, errors_only=False):
    """Lignes que l'éditeur affiche pour ce flux. [run-result] en est absent."""
    pending = None
    shown = []
    for line in lines:
        pending, step = editor_output_step(pending, line, verbose, errors_only)
        shown.extend(step)
    if pending is not None and _ordinary_visible(pending, verbose, errors_only):
        shown.append(pending)
    return shown
# --- end editor output filter ---


def _parse_delete_guard_line(line):
    """Ligne machine du moteur « @@DELETE-GUARD\tn\tt\tdossier » (dossier
    refusé par le garde-fou de masse). Retourne (dossier, n, t) — t None si le
    dossier n'a pas pu être mesuré — ou None si la ligne est illisible."""
    parts = line.rstrip("\n").split("\t")
    if len(parts) != 4 or parts[0] != "@@DELETE-GUARD" or not parts[3]:
        return None
    try:
        n = int(parts[1])
        t = int(parts[2]) if parts[2] else None
    except ValueError:
        return None
    return parts[3], n, t


class MappingEditor(tk.Tk):
    def __init__(self, config_path=None, first_run=False):
        super().__init__()
        # Premier lancement (aucun réglage) : l'assistant prend en charge le
        # CLI et la connexion — les avis de démarrage qui en parlent se taisent.
        self._first_run = bool(first_run and setup_wizard is not None
                               and _HAS_CONFIG and _HAS_REALTIME)
        install_ui_pump(self)                # canal fil-secondaire → fil principal
        self.title(APP_TITLE)
        self.geometry("1060x700")
        self.minsize(880, 580)

        # Icône de la fenêtre (barre des tâches / Alt+Tab). On garde une
        # référence sur self pour que l'image ne soit pas détruite par le
        # ramasse-miettes (sinon l'icône disparaît).
        self._set_window_icon()

        self.config_path = config_path
        self.mappings = []  # liste de dicts {type, source, dest_parent, [exclusions]}
        # Clés de premier niveau que cette version ne gère pas (écrites par une
        # version plus récente, ex. "sync_mappings") : conservées telles quelles
        # à l'enregistrement, sans autre effet.
        self._extra_top = {}
        # Sonde d'auth : verrou de sérialisation (voir _check_auth_settled) et
        # marqueur « un message d'erreur d'auth est affiché en barre d'état »
        # (pour l'EFFACER dès que la session redevient bonne — sinon témoin vert
        # et message rouge coexistent, contradiction constatée en production).
        self._auth_lock = threading.Lock()
        self._auth_error_in_status = False
        self._account_email = None   # adresse du VRAI compte connecté (cache)
        self._cli_ok = None          # dernier verdict du témoin du CLI
        # Sonde d'événements : dernier état connu (dict de probe-status.json),
        # verrou (une vérification à la fois) et heure de la dernière, pour ne
        # pas la solliciter à chaque reprise du focus.
        self._probe_doc = None
        self._probe_lock = threading.Lock()
        self._probe_last = 0.0
        # AMORÇAGE INTELLIGENT de l'identité NAS stable : si le réglage
        # « account_name » est vide et que des unités systemd existent déjà,
        # on le sème avec l'identité ACTUELLE (dérivée du chemin des unités) —
        # les installations existantes (user1, user2) sont préservées telles
        # quelles, sans rien taper. Installation neuve (pas d'unités) : le
        # réglage sera semé avec l'adresse Proton complète à la première
        # connexion réussie (voir _check_auth_settled).
        if _HAS_CONFIG and _HAS_REALTIME and not appconfig.account_name():
            try:
                old_units = realtime_manager.read_units_mappings_path()
                if old_units:
                    appconfig.set_account_name(
                        realtime_manager.user_from_mappings_path(old_units))
            except Exception:
                pass
        self.global_exclusions = {"names": [], "patterns": []}  # exclusions globales
        self.dirty = False
        self.sync_process = None  # processus de synchro en cours, le cas échéant

        # Options de lancement (cases à cocher)
        self.opt_dry_run = tk.BooleanVar(value=False)
        self.opt_verify_hash = tk.BooleanVar(value=False)
        self.opt_ignore_cache = tk.BooleanVar(value=False)
        self.opt_verbose = tk.BooleanVar(value=False)
        self.opt_delete = tk.BooleanVar(value=False)
        # Filtre d'AFFICHAGE seulement (n'affecte pas le moteur ni le log disque) :
        # quand coché, la zone de sortie ne montre que les lignes d'erreur/avertis-
        # sement (❌ ⚠ ⛔ / « échec »/« failed »). Utile pour vérifier vite ce qui a
        # coincé sans dérouler tout le journal. Re-décochable à tout moment.
        self.opt_errors_only = tk.BooleanVar(value=False)

        # Miroirs Python simples des DEUX cases d'AFFICHAGE (Détaillé / Erreurs
        # seules), tenus à jour sur le FIL PRINCIPAL via une trace. _render_line
        # (appelé depuis le fil LECTEUR de la sortie) et la fin de
        # _run_sync_thread (fil lecteur aussi) lisent ces attributs au lieu
        # d'appeler Variable.get() hors du fil principal : Tk n'est pas
        # thread-safe, alors qu'un attribut Python se lit sans risque depuis
        # n'importe quel fil. La trace ne s'exécute que là où la Var est écrite
        # (les cases, sur le fil principal), donc le miroir reste juste.
        self._verbose_flag = bool(self.opt_verbose.get())
        self._errors_only_flag = bool(self.opt_errors_only.get())
        self.opt_verbose.trace_add(
            "write",
            lambda *a: setattr(self, "_verbose_flag", bool(self.opt_verbose.get())))
        self.opt_errors_only.trace_add(
            "write",
            lambda *a: setattr(self, "_errors_only_flag", bool(self.opt_errors_only.get())))

        self._build_ui()

        if self.config_path and os.path.exists(self.config_path):
            self._load(self.config_path)
        else:
            self._update_title()
            self._update_excl_summary()

        # Capacité du CLI (sait-il supprimer dans « Partagé avec moi » ?) et
        # contrôle de version : sondés en ARRIÈRE-PLAN. Sonder coûte plusieurs
        # secondes au tout premier appel (le binaire initialise le SDK avant de
        # répondre) ; le faire ici, synchroniquement, retardait d'autant
        # l'affichage de la fenêtre. None = pas encore connu.
        self._cli_shared_delete = None
        self._cli_probe_q = queue.Queue()
        # Binaire du CLI absent : contrôle INSTANTANÉ (os.path.exists), donc pas
        # de fil ni de file — inutile d'appliquer ici le motif de la sonde de
        # version, qui existe parce qu'elle EXÉCUTE le binaire. Différé par
        # after() : le dialogue prend un grab, et une fenêtre pas encore
        # affichée ne peut pas en recevoir. Sans binaire, RIEN ne fonctionne
        # (ni synchro, ni connexion, ni amorçage) — mais l'édition des mappings
        # reste possible, donc on informe sans jamais fermer l'application.
        if self._first_run:
            # Une installation neuve découvre tout par l'assistant : les
            # nouveautés d'une mise à jour ne la concernent pas.
            self._mark_news_seen()
            self.after(500, lambda: self.on_setup_wizard())
        else:
            self.after(400, self._check_cli_present_at_startup)
            self.after(1500, self._maybe_show_news)
        # Ancienne unité sans RestartPreventExitStatus=5 : le contrôle est
        # différé comme la sonde CLI. Pas de lecture du fichier ni de
        # systemctl dans __init__.
        self.after(400, self._refresh_legacy_service_unit)
        # Même motif : le dialogue prend un grab, donc pas dans __init__ avant
        # que la fenêtre puisse s'afficher. Un passage moteur qui a déjà copié
        # le fichier laisse la clé en place ; seul l'éditeur la retire.
        self.after(450, self._startup_notices)
        self._start_cli_version_probe()

        # Mise à jour du code pendant que la fenêtre est ouverte : rappel jaune,
        # puis relance automatique dès que la fenêtre est au repos.
        self._code_watch = None
        self._code_update_ready = False
        if code_update is not None:
            try:
                self._code_watch = code_update.CodeWatch(code_update.EDITOR)
            except Exception:
                self._code_watch = None
        if self._code_watch is not None:
            self.after(CODE_UPDATE_TICK_MS, self._code_update_tick)

        # Détection automatique de l'état d'authentification Proton, en arrière-plan
        # (ne bloque pas le démarrage). Met à jour l'étiquette du bouton, et si la
        # session est indisponible (token expiré ou trousseau verrouillé), le
        # signale discrètement dans la barre d'état pour guider vers le bouton.
        if _HAS_REALTIME:
            self.after(300, self._detect_auth_at_startup)
            # Re-vérifier quand la fenêtre reprend le focus (ex. après s'être
            # reconnecté ailleurs) : l'affichage ne reste jamais périmé.
            self._auth_focus_after = None
            self.bind("<FocusIn>", self._on_focus_auth)

        # (Le contrôle de version du CLI et l'avis sur la normalisation des
        # extensions sont déclenchés par la sonde d'arrière-plan ci-dessus, une
        # fois le résultat disponible — la fenêtre est alors déjà affichée.)

        # Rafraîchissement périodique (lent) de la colonne d'état : filet pour les
        # changements survenus HORS du GUI (planification/temps réel qui consolide
        # un mapping pendant que la fenêtre est ouverte). Les changements FAITS dans
        # le GUI (exclusions, mappings) rafraîchissent, eux, immédiatement.
        self.after(4000, self._state_slow_tick)

        # Pompe de sortie : un unique consommateur, côté thread PRINCIPAL, vide une
        # file thread-safe par LOTS. Remplace les after() inter-threads déposés
        # ligne par ligne depuis le thread moteur (qui, sous rafale — ex. milliers
        # de « 🗑 corbeille » d'un amorçage --delete — saturaient l'UI et figeaient
        # la sortie). Ici : une seule insertion + un seul autoscroll par lot.
        self._out_queue = queue.Queue()
        self.after(80, self._pump_output)

    def _state_slow_tick(self):
        try:
            self._refresh_state_column()
        except Exception:
            pass
        # La ligne de la sonde suit ce que le MOTEUR a consigné (relève du
        # temps réel, passages planifiés) : sans cela, une session coupée
        # ailleurs ne se voyait qu'au prochain événement de la fenêtre.
        try:
            self._follow_probe_status()
        except Exception:
            pass
        self.after(30000, self._state_slow_tick)   # toutes les 30 s

    def _on_focus_auth(self, _event=None):
        # Anti-rebond : <FocusIn> se déclenche souvent ; on ne sonde qu'après une
        # courte pause de stabilité, et pas en rafale.
        if getattr(self, "_auth_focus_after", None):
            try:
                self.after_cancel(self._auth_focus_after)
            except Exception:
                pass
        self._auth_focus_after = self.after(600, self._detect_auth_at_startup)

    def _sync_in_progress(self):
        """True si un passage moteur tourne (synchro OU amorçage/réinitialisation).
        Pendant un passage, une sonde d'auth concurrente est peu fiable (le moteur
        tient le trousseau) — et de toute façon un passage qui tourne PROUVE que la
        session est valide."""
        proc = getattr(self, "sync_process", None)
        if proc is not None and proc.poll() is None:
            return True
        return bool(getattr(self, "_prime_running", False))

    def _check_auth_settled(self):
        """Sonde d'auth FIABILISÉE — point unique pour TOUS les indicateurs
        (démarrage, focus, dialogue Configuration, amorçage).

        - SÉRIALISÉE (verrou) : plusieurs sondes peuvent se déclencher quasi
          simultanément (celle du <FocusIn> + celle du dialogue Configuration,
          par exemple) et se disputer le trousseau — c'était la cause des faux
          « session expirée » à l'ouverture de Configuration alors que le
          témoin venait d'être peint en vert. Ici, elles passent une à la fois.
        - TOLÉRANTE : un premier « non » est revérifié après 2,5 s (faux
          négatif transitoire connu — même principe que la sonde d'amorçage).
          Un VRAI échec, lui, persiste sur les deux essais.

        Retourne True/False, ou None si la sonde n'a pas pu conclure — dans ce
        cas l'appelant NE repeint PAS (on ne remplace pas un état affiché par
        une incertitude)."""
        with self._auth_lock:
            try:
                ok = realtime_manager.check_auth()
                if not ok:
                    time.sleep(2.5)
                    ok = bool(realtime_manager.check_auth())
            except Exception:
                return None
            # Adresse du VRAI compte connecté (pas un nom dérivé du fichier de
            # mappings) : récupérée UNE fois au premier succès, sous le même
            # verrou (aucun appel CLI concurrent), mise en cache. Invalidée dès
            # qu'une sonde échoue — une reconnexion peut être un AUTRE compte.
            try:
                if ok and self._account_email is None and _HAS_ENGINE:
                    # Adresse pour le TÉMOIN seulement. L'identité NAS, elle,
                    # n'est PAS semée ici : c'est un nom neutre user{n} attribué
                    # au premier usage réel (ensure_nas_identity) — indépendant
                    # du compte Proton, qui peut changer.
                    self._account_email = _ENGINE.get_account_email()
                elif not ok:
                    self._account_email = None
            except Exception:
                pass
            return ok

    def _startup_notices(self):
        """Les avis d'ouverture, l'un APRÈS l'autre : chaque dialogue attend
        sa fermeture (wait_window), deux after() séparés les empileraient."""
        self._announce_settings_move()
        self._announce_restarts()

    def _announce_restarts(self):
        """Une fois : les programmes relancés d'eux-mêmes après une mise à
        jour du code, avec l'heure de chaque relance. Le fichier d'état est
        vidé à la lecture (code_update.take_restarts)."""
        if code_update is None:
            return
        try:
            items = code_update.take_restarts()
        except Exception:
            items = []
        if not items:
            return
        names = {
            code_update.CONSUMER: _("Real-time sync"),
            code_update.WATCHER: _("Local file watcher"),
            code_update.TRAY: _("Status icon"),
            code_update.EDITOR: _("This window"),
        }
        lines = []
        for item in items:
            try:
                hhmm = time.strftime("%H:%M", time.localtime(float(item.get("time"))))
            except (TypeError, ValueError, OverflowError, OSError):
                hhmm = "?"
            lines.append("• " + _("{name}, at {time}").format(
                name=names.get(item.get("name"), item.get("name")), time=hhmm))
        dlg_info(self, _("The application was updated. These parts restarted "
                         "by themselves with the new code:") + "\n\n"
                 + "\n".join(lines),
                 title=_("Update applied"))

    def _code_update_tick(self):
        """Toutes les CODE_UPDATE_TICK_MS : le code a-t-il changé (dépôt
        terminé et compilable) ? Si oui, rappel jaune ; puis relance dès que la
        fenêtre est au repos. Ne pose jamais de question, n'interrompt rien."""
        try:
            if not self._code_update_ready and self._code_watch.ready():
                self._code_update_ready = True
                self._show_update_banner()
            if self._code_update_ready and self._idle_for_restart():
                argv = [os.path.abspath(__file__)]
                if self.config_path:
                    argv.append(self.config_path)
                self._code_watch.restart(argv)
        except Exception:
            pass
        self.after(CODE_UPDATE_TICK_MS, self._code_update_tick)

    def _show_update_banner(self):
        if getattr(self, "_update_banner", None) is not None:
            return
        self._update_banner = tk.Label(
            self._update_banner_slot,
            text=_("The application was updated: close and reopen this window."),
            bg="#fde68a", fg="#3f3f46", anchor="w", padx=10, pady=4)
        self._update_banner.pack(fill="x")

    def _idle_for_restart(self):
        """Relance permise seulement si rien ne serait perdu ni interrompu :
        aucun mapping modifié non enregistré, aucun passage en cours (synchro,
        amorçage, réinitialisation), aucune fenêtre secondaire ouverte."""
        if self.dirty or self._sync_in_progress():
            return False
        if self.grab_current() is not None:
            return False
        for w in self.winfo_children():
            if isinstance(w, tk.Toplevel):
                return False
        return True

    def _announce_settings_move(self):
        """Une fois : où sont les réglages, l'ancien fichier n'est plus lu,
        et quel dossier ajouter aux sauvegardes.

        Le texte et le retrait de la clé sont dans paths (appelables sans Tk).
        """
        try:
            import paths
        except ImportError:
            return
        if not paths.settings_move_notice_pending():
            return
        dlg_info(self, paths.settings_move_notice_text(),
                 title=_("Settings location"))
        paths.clear_settings_move_notice()

    def _check_cli_present_at_startup(self):
        """Prévient si le binaire `proton-drive` est introuvable, et propose
        d'ouvrir la Configuration pour le régler.

        Le texte vient de config.cli_missing_explanation() — la MÊME source que
        le message du moteur, pour que les deux ne divergent jamais. Motivation :
        un utilisateur avait déposé le binaire dans un dossier de son choix en
        s'attendant à ce que l'application l'y trouve ; le GUI ne disait alors
        que « check its path », sans indiquer ni où il cherchait, ni que la
        fenêtre Configuration comporte un champ pour cela.

        Ne s'affiche qu'une fois par lancement, et n'empêche jamais de
        travailler : on peut éditer ses mappings sans binaire.
        """
        try:
            if _HAS_CONFIG and appconfig.cli_is_usable(cli_path()):
                return
            if not _HAS_CONFIG:
                return
            msg = "\n".join(appconfig.cli_unusable_explanation(cli_path()))
            if dlg_confirm(self, msg, title=_("Proton CLI unusable"),
                           kind="warning",
                           ok_text=_("Open Configuration…"),
                           cancel_text=_("Later")):
                self.on_configuration()
        except Exception:
            # Un avis ne doit jamais empêcher l'application de démarrer.
            pass

    def _refresh_legacy_service_unit(self):
        """Réécrit l'unité planifiée si un passage en échec serait encore
        relancé, ou si l'application l'a générée avec un libellé qui n'est plus
        le sien (schedule_manager.service_needs_refresh). Lecture et systemctl
        dans un fil démon ; le statut revient par _ui. Silence s'il n'y a pas
        d'unité, ou s'il n'y a rien à réécrire."""
        if not _HAS_SCHEDULE:
            return

        def work():
            try:
                check = getattr(schedule_manager, "service_needs_refresh",
                                schedule_manager.service_missing_restart_prevent_5)
                needs = check()
            except Exception:
                return
            if not needs:
                return
            try:
                ok, message = schedule_manager.refresh_units()
            except Exception as exc:
                ok, message = False, str(exc)

            def apply():
                self._report_legacy_unit_refresh(ok, message)

            self._ui(apply)

        threading.Thread(target=work, daemon=True).start()

    def _report_legacy_unit_refresh(self, ok, message):
        """Annonce, sur le fil principal, le résultat de la réécriture."""
        if ok:
            self.status.set(_(
                "Scheduled service rewritten for this version of the application."))
            return
        detail = (message or "").strip().replace("\n", " ")
        if detail and len(detail) <= 160:
            self.status.set(
                _("Scheduled service update failed: {e}").format(e=detail))
        else:
            self.status.set(_("Scheduled service update failed."))

    def _start_cli_version_probe(self):
        """Lance la sonde de version du CLI dans un FIL SÉPARÉ, puis scrute le
        résultat depuis le fil principal. Tk n'étant pas thread-safe (et `after()`
        n'étant appelable que depuis le fil principal), le fil dépose son résultat
        dans une file que le scrutateur relève — même motif que l'écouteur
        d'instance unique. La fenêtre s'affiche donc immédiatement ; l'avis de
        version arrive ensuite, sur une fenêtre déjà visible."""
        def work():
            try:
                status, version = _ENGINE.cli_version_status()
                shared = bool(_ENGINE.cli_supports_shared_delete())
            except Exception:
                # shared=None = INDÉTERMINÉ (et non False) : on ne mémorise jamais
                # un échec de sonde (règle du projet). Le poll ne figera donc pas
                # False ; la prochaine consultation re-sondera.
                status, version, shared = "unknown", None, None
            self._cli_probe_q.put((status, version, shared))
        if not _HAS_ENGINE:
            self._cli_shared_delete = False
            return
        threading.Thread(target=work, daemon=True).start()
        self.after(150, self._poll_cli_version_probe)

    def _poll_cli_version_probe(self):
        """Relève le résultat de la sonde (fil principal) et enchaîne les avis."""
        try:
            status, version, shared = self._cli_probe_q.get_nowait()
        except queue.Empty:
            self.after(150, self._poll_cli_version_probe)
            return
        # Ne mémoriser QUE si la sonde a abouti : None = échec transitoire
        # (trousseau momentanément verrouillé, réseau) -> laisser inconnu pour
        # re-sonder plus tard, jamais figer False pour toute la session.
        if shared is not None:
            self._cli_shared_delete = shared
        self._announce_cli_version(status, version)

    def _shared_delete_capability(self):
        """Le CLI sait-il supprimer dans « Partagé avec moi » ? Valeur connue si
        la sonde d'arrière-plan a abouti ; sinon sondée MAINTENANT (cas rare :
        ouvrir un dialogue de mapping dans la seconde qui suit le démarrage). Le
        coût est alors faible, le moteur mettant le résultat en cache sur disque.
        Repli conservateur (False = verrou maintenu) si indéterminable."""
        if self._cli_shared_delete is None:
            try:
                self._cli_shared_delete = bool(
                    _HAS_ENGINE and _ENGINE.cli_supports_shared_delete())
            except Exception:
                # Échec de sonde : NE PAS mémoriser (on reste None pour re-sonder
                # au prochain appel). On renvoie False pour CE geste seulement —
                # repli conservateur (verrou « ajout seul » maintenu) — sans figer
                # l'état de la session.
                return False
        return self._cli_shared_delete

    # ── Nouveautés d'une mise à jour ─────────────────────────────────────
    # Montrées une fois à une installation EXISTANTE (réglages déjà présents)
    # dont le niveau vu est plus ancien. Fermer la fenêtre la marque vue ; la
    # ligne d'état de la sonde reste le rappel. Monter NEWS_LEVEL quand une
    # version a de nouveau quelque chose à dire, et réécrire news_text().

    NEWS_LEVEL = 1

    @staticmethod
    def news_text():
        return "\n\n".join([
            _("This version brings changes. Only one asks something of you: "
              "connecting the events probe."),
            _("The events probe\nA second program that reads what changes on "
              "Proton. With it, the application knows which folders were "
              "changed on Proton by something other than itself, from the web "
              "site or another device: “🔎 Changes on Proton…” shows them. It "
              "also knows when a mapping's Proton folder has gone. It signs in "
              "to your account separately from the CLI, so Proton asks for "
              "your credentials a second time. Without the probe, syncing "
              "goes on as before, but without this information."),
            _("One check per mapping, once\nOnce the probe is connected, each "
              "mapping needs a full check of its Proton folder: in “🔎 Changes "
              "on Proton…”, the “🔍 Check these folders” button. You can do it "
              "mapping by mapping, whenever you like. It takes about 4 seconds "
              "per folder: under 10 minutes for a hundred folders, close to an "
              "hour for 800."),
            _("Two-way mappings\nA mapping can now sync both ways: what "
              "changes on Proton comes back here. It is an option, chosen "
              "mapping by mapping in “✏ Edit”. Your current mappings stay "
              "upload-only. A two-way mapping needs the events probe. In real "
              "time, a change of its exclusions is applied within a minute, "
              "without priming again."),
            _("The cache\nThe application's cache is now kept in its "
              "database. It moves by itself at the first pass, with nothing "
              "recomputed: your mappings keep their state."),
            _("The mass-deletion guard\nIt refuses a pass that would send to "
              "the trash at least 20 items and more than half of one folder. "
              "New installations start with it on. Yours keeps it as it was: "
              "off, unless you had turned it on. You can turn it on in "
              "“⚙ Configuration…”."),
        ])

    def _mark_news_seen(self):
        if _HAS_CONFIG:
            try:
                appconfig.set_seen_news(self.NEWS_LEVEL)
            except Exception:
                pass

    def _maybe_show_news(self):
        if not _HAS_CONFIG:
            return
        try:
            if appconfig.seen_news() >= self.NEWS_LEVEL:
                return
        except Exception:
            return
        # Une autre boîte est ouverte (le CLI au démarrage, par exemple) :
        # attendre qu'elle soit fermée plutôt que d'empiler les fenêtres.
        if self.grab_current() is not None or any(
                isinstance(w, tk.Toplevel) and w.state() != "withdrawn"
                for w in self.winfo_children()):
            self.after(1000, self._maybe_show_news)
            return
        self._mark_news_seen()
        if dlg_confirm(self, self.news_text(), title=_("What's new in this version"),
                       kind="info", ok_text=_("Connect the probe…"),
                       cancel_text=_("Close")):
            self.on_setup_wizard(start="probe")

    def on_setup_wizard(self, start="welcome"):
        """Ouvre l'assistant de démarrage (une seule fenêtre à la fois)."""
        if setup_wizard is None:
            return None
        return setup_wizard.open_wizard(self, sys.modules[__name__], start=start)

    def _announce_cli_version(self, status, version):
        """Compare la version du CLI installé à celle sur laquelle le projet a été
        testé, et propose de QUITTER pour corriger la situation. Les comportements
        du CLI diffèrent d'une version à l'autre : seule la version documentée a
        été validée. On propose, on n'impose pas — « Continuer » reste possible.
        (Le MOTEUR, lui, tourne sans écran : il se contente d'une ligne
        d'avertissement et ne bloque jamais — voir proton_sync.)"""
        if not _HAS_ENGINE or self._first_run:
            # Premier lancement : la page CLI de l'assistant dit la version.
            self._maybe_disable_rename_ext()
            return
        try:
            tested = _ENGINE.CLI_TESTED_VERSION
        except Exception:
            self._maybe_disable_rename_ext()
            return
        if status == "ok":
            self._maybe_disable_rename_ext()
            return
        if status == "older":
            msg = _("The installed Proton CLI is {v}, but this application was "
                    "tested with {t}.\n\nAn older CLI lacks behaviours the "
                    "application relies on, so some features stay restricted.\n\n"
                    "You can quit to install {t}, or continue at your own risk."
                    ).format(v=version, t=tested)
        elif status == "newer":
            msg = _("The installed Proton CLI is {v}, which is newer than {t} — "
                    "the version this application was tested with.\n\nNewer "
                    "releases can change behaviour in ways that have not been "
                    "validated here.\n\nYou can quit to reinstall {t}, or "
                    "continue at your own risk.").format(v=version, t=tested)
        else:
            # Version indéterminable ET binaire absent : NE RIEN DIRE ICI.
            # _check_cli_present_at_startup a déjà affiché un dialogue complet
            # (les trois emplacements cherchés, plus un bouton qui ouvre la
            # Configuration). En enchaîner un second parlerait d'un « problème
            # de version » là où il n'y a pas de binaire du tout : deux
            # dialogues empilés pour une seule cause, dont le second est
            # trompeur. Quand le binaire EST là mais que la version reste
            # illisible, l'avertissement garde en revanche tout son sens.
            if not (_HAS_CONFIG and appconfig.cli_is_usable(cli_path())):
                self._maybe_disable_rename_ext()
                return
            msg = _("The Proton CLI version could not be determined. This "
                    "application was tested with {t}.\n\nYou can quit to check "
                    "your installation, or continue at your own risk."
                    ).format(t=tested)
        if dlg_confirm(self, msg, title=_("Proton CLI version"), kind="warning",
                       ok_text=_("Quit"), cancel_text=_("Continue anyway")):
            self.destroy()
            return
        self._maybe_disable_rename_ext()

    def _maybe_disable_rename_ext(self):
        """Désactive UNE SEULE FOIS la normalisation des extensions, avec avis.

        À partir du CLI 0.5.0 le type de média est correct même avec une extension
        en majuscules : le contournement (qui RENOMME des fichiers locaux) n'est
        plus nécessaire. On le décoche donc d'office, on explique, et on mémorise
        que c'est fait. Si l'utilisateur le réactive — pour normaliser par
        discipline, ou pour réparer d'anciens téléversements mal typés — on n'y
        touche PLUS JAMAIS."""
        if not (_HAS_CONFIG and _HAS_ENGINE):
            return
        try:
            if appconfig.rename_ext_auto_disabled():
                return                      # déjà fait : le choix de l'utilisateur prime
            # Même décision que le moteur (lecture seule). On n'écrit le fichier
            # que pour mémoriser la bascule unique, et le dialogue reste ici.
            if appconfig.effective_rename_ext(_ENGINE.cli_supports_shared_delete):
                return                      # CLI ancien, ou choix explicite : on garde
            if not appconfig.rename_ext_enabled():
                appconfig.set_rename_ext_auto_disabled(True)   # déjà décoché
                return
            appconfig.set_rename_ext_enabled(False)
            appconfig.set_rename_ext_auto_disabled(True)
        except Exception:
            return
        dlg_info(self, _(
            "Automatic lowercasing of file extensions has been turned off.\n\n"
            "The Proton CLI now detects the media type correctly even when the "
            "extension is uppercase, so renaming your local files is no longer "
            "needed.\n\nYou can turn it back on in Configuration if you prefer "
            "your extensions normalised anyway, or to repair older uploads that "
            "were sent with an uppercase extension. Your choice will be kept."),
            title=_("File extensions"))

    def _detect_auth_at_startup(self):
        def work():
            # Sonde peu fiable pendant qu'un passage tient le trousseau : un
            # check_auth concurrent peut renvoyer un faux « verrouillé » et peindre
            # un faux « session expirée ». On ne touche donc PAS à l'indicateur
            # pendant un passage (le succès du passage le corrigera à la fin).
            if self._sync_in_progress():
                return
            # Binaire absent : la sonde ne peut RIEN dire de la session. Elle
            # échoue faute de CLI à exécuter, pas parce que le jeton a expiré —
            # peindre « session expirée » enverrait l'utilisateur se reconnecter
            # pour un problème qui n'a aucun rapport, et le bouton de connexion
            # échouerait à son tour. On nomme la vraie cause et on renvoie vers
            # le champ qui la corrige.
            if not (_HAS_CONFIG and appconfig.cli_is_usable(cli_path())):
                # 1.25.4 — peinture déléguée au point unique, désormais
                # partagé avec la fenêtre Configuration.
                self._ui(self._paint_cli_unusable)
                return
            ok = self._check_auth_settled()
            if ok is None:
                return
            def apply():
                self._set_auth_state(ok)
                if not ok and hasattr(self, "status"):
                    self.status.set(_("Proton session unavailable (expired token "
                        "or locked keyring) — open “⚙ Configuration…” to sign in."))
                    self._auth_error_in_status = True
            self._ui(apply)
            # Puis la sonde : l'adresse du CLI est connue, la comparaison peut
            # se faire.
            self._refresh_probe_line()
        threading.Thread(target=work, daemon=True).start()

    # ---------- UI ----------
    def _set_window_icon(self):
        """Définit l'icône de la fenêtre (barre des tâches, Alt+Tab) à partir
        du PNG « icone.png » situé dans le dossier de l'application. Silencieux
        si le fichier est absent ou illisible — l'app démarre quand même."""
        if not os.path.exists(WINDOW_ICON_PATH):
            return
        try:
            # On garde la référence sur self pour éviter que l'image soit
            # libérée par le ramasse-miettes (sinon l'icône disparaît aussitôt).
            self._icon_image = tk.PhotoImage(file=WINDOW_ICON_PATH)
            self.iconphoto(True, self._icon_image)
        except Exception:
            pass  # format non lisible par Tk (ex. un .ico renommé) -> on ignore

    def _build_ui(self):
        # Barre d'outils sur deux rangées pour éviter tout débordement
        # horizontal, quelle que soit la largeur de la fenêtre.
        # Rangée 1 : actions sur le FICHIER de mappings.
        toolbar1 = ttk.Frame(self, padding=(8, 8, 8, 2))
        toolbar1.pack(side="top", fill="x")
        ttk.Button(toolbar1, text=_("📂 Open…"), command=self.on_open).pack(side="left", padx=2)
        ttk.Button(toolbar1, text=_("💾 Save"), command=self.on_save).pack(side="left", padx=2)
        ttk.Button(toolbar1, text=_("💾 Save as…"), command=self.on_save_as).pack(side="left", padx=2)
        ttk.Separator(toolbar1, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(toolbar1, text=_("🌐 Global exclusions…"), command=self.on_edit_global_exclusions).pack(side="left", padx=2)
        ttk.Separator(toolbar1, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(toolbar1, text=_("⏰ Schedule…"), command=self.on_edit_schedule).pack(side="left", padx=2)
        ttk.Button(toolbar1, text=_("⚡ Real-time…"), command=self.on_edit_realtime).pack(side="left", padx=2)
        ttk.Separator(toolbar1, orient="vertical").pack(side="left", fill="y", padx=8)
        # Un SEUL bouton pour tout ce qui relève des préférences : compte Proton
        # (connexion), langue et réglages d'installation — la barre d'outils était
        # surchargée. L'état de connexion, lui, vit en bas à droite (témoin).
        ttk.Button(toolbar1, text=_("⚙ Configuration…"),
                   command=self.on_configuration).pack(side="left", padx=2)

        # Rangée 2 : actions sur le MAPPING sélectionné.
        toolbar2 = ttk.Frame(self, padding=(8, 2, 8, 6))
        toolbar2.pack(side="top", fill="x")
        ttk.Button(toolbar2, text=_("➕ Folder…"), command=self.on_add_folder).pack(side="left", padx=2)
        ttk.Button(toolbar2, text=_("➕ File…"), command=self.on_add_file).pack(side="left", padx=2)
        ttk.Button(toolbar2, text=_("✏ Edit"), command=self.on_edit_mapping).pack(side="left", padx=2)
        ttk.Button(toolbar2, text=_("🚫 Mapping exclusions"), command=self.on_edit_mapping_exclusions).pack(side="left", padx=2)
        ttk.Button(toolbar2, text=_("🗑 Delete"), command=self.on_remove).pack(side="left", padx=2)
        ttk.Button(toolbar2, text=_("↪ Move to file…"), command=self.on_move_mapping).pack(side="left", padx=2)
        # Assistant de démarrage : au bout de la deuxième rangée. La première
        # est pleine en français et en allemand à 1024 px (bouton coupé, vérifié).
        if setup_wizard is not None and _HAS_CONFIG and _HAS_REALTIME:
            ttk.Separator(toolbar2, orient="vertical").pack(side="left", fill="y", padx=8)
            ttk.Button(toolbar2, text=_("Setup assistant…"),
                       command=self.on_setup_wizard).pack(side="left", padx=2)

        # Ligne de résumé des exclusions globales (juste sous la barre d'outils)
        self.excl_summary = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.excl_summary, anchor="w",
                  padding=(10, 2), foreground="#555577").pack(side="top", fill="x")

        # Bas de la fenêtre (placé AVANT le paned pour rester collé en bas) :
        # un seul bloc de deux rangées. À DROITE, les deux témoins l'un sous
        # l'autre — la sonde d'événements (avec son bouton de connexion quand il
        # paraît), puis le CLI (le témoin de connexion Proton ; l'action vit
        # dans « ⚙ Configuration… »). À GAUCHE, le message de statut, sur toute
        # la hauteur des deux rangées : un message de deux lignes (un chemin
        # Proton, la marche à suivre d'un ♻) tient dans la place qui existe
        # déjà, au lieu d'agrandir la fenêtre ou d'être coupé à droite.
        statusbar = ttk.Frame(self)
        statusbar.pack(side="bottom", fill="x")
        statusbar.columnconfigure(0, weight=1)
        # Ligne PERMANENTE de la sonde, présente même vide, de la hauteur du
        # bouton qu'elle peut porter (rangée de hauteur minimale fixe) : rien
        # ne bouge quand son contenu change. Le témoin du CLI garde sa place.
        self.probe_row = ttk.Frame(statusbar)
        self.probe_row.grid(row=0, column=1, sticky="e")
        self.probe_status = tk.StringVar(value="")
        self.probe_label = ttk.Label(self.probe_row, textvariable=self.probe_status,
                                     anchor="e", padding=(8, 0))
        # Collée au BAS de sa ligne (anchor « se ») : centrée dans la hauteur
        # du bouton, elle flottait loin du témoin du CLI.
        self.probe_label.pack(side="right", anchor="se")
        self.probe_btn = ttk.Button(self.probe_row, text=_("🔑 Sign in to Proton"),
                                    command=self.on_sign_in_all)
        # Sonde absente, trop ancienne ou d'une autre version que celle
        # attendue : le même geste que --install-probe, depuis l'interface.
        self.probe_install_btn = ttk.Button(
            self.probe_row, text=_("⬇ Install the events probe"),
            command=self.on_install_probe)
        statusbar.update_idletasks()
        statusbar.rowconfigure(0, minsize=self.probe_btn.winfo_reqheight())
        self.auth_status = tk.StringVar(value="")
        self.auth_label = ttk.Label(statusbar, textvariable=self.auth_status,
                                    anchor="e", padding=(8, 4))
        self.auth_label.grid(row=1, column=1, sticky="e")
        # Le message : largeur demandée minimale (width=1), la colonne prend
        # le reste, et le retour à la ligne suit la largeur réellement obtenue.
        self.status = tk.StringVar(value=_("Ready."))
        self.status_label = ttk.Label(statusbar, textvariable=self.status,
                                      anchor="w", justify="left", width=1,
                                      padding=(8, 4))
        self.status_label.grid(row=0, column=0, rowspan=2, sticky="nsew")
        self.status_label.bind(
            "<Configure>", lambda e: self.status_label.configure(
                wraplength=max(e.width - 16, 100)))
        # Emplacement du rappel « application mise à jour » : vide (hauteur
        # nulle) tant qu'il n'y a rien à dire, juste au-dessus de la barre.
        self._update_banner_slot = tk.Frame(self, height=0)
        self._update_banner_slot.pack(side="bottom", fill="x")

        # --- Zone de lancement de la synchro (au-dessus de la barre d'état) ---
        run_frame = ttk.LabelFrame(self, text=_("Manual sync"), padding=8)
        run_frame.pack(side="bottom", fill="x", padx=8, pady=(4, 4))

        # Deux colonnes : ACTIONS à gauche (empilées), OPTIONS à droite (en
        # colonne, « ? » alignés en grille). Les contrôles de VUE de la sortie
        # (Erreurs seules, Effacer) NE SONT PLUS ici : ils pilotent la sortie
        # PARTAGÉE (synchro manuelle ET cache) et vivent désormais dans la zone
        # « Sortie de la synchro ». « Ignorer cache » reste retiré (couvert par
        # « Réinitialiser le mapping ») ; opt_ignore_cache subsiste (toujours False).
        run_frame.columnconfigure(1, weight=1)   # pousse la colonne d'options à droite

        # Colonne gauche : actions empilées, largeur uniforme.
        actions = ttk.Frame(run_frame)
        actions.grid(row=0, column=0, sticky="nw")
        self.run_button = ttk.Button(actions, text=_("▶ Run sync"),
                                     command=self.on_run_sync, width=22)
        self.run_button.pack(side="top", anchor="w", pady=1)
        self.stop_button = ttk.Button(actions, text=_("⏹ Stop"),
                                      command=self.on_stop_sync, state="disabled", width=22)
        self.stop_button.pack(side="top", anchor="w", pady=1)
        ttk.Button(actions, text=_("📋 Copy command"),
                   command=self.on_copy_command, width=22).pack(side="top", anchor="w", pady=1)

        # Colonne droite : options en COLONNE, « ? » alignés (grille). Chaque
        # option occupe une rangée : case en colonne 0, « ? » en colonne 1 → tous
        # les « ? » s'alignent. La rangée avancée (SHA1) est réservée en permanence
        # (masquée tant que non dépliée) pour que la hauteur ne bouge pas.
        opts = ttk.Frame(run_frame)
        opts.grid(row=0, column=1, sticky="ne")
        self._add_option_grid(opts, 0, 0, _("Test (dry-run)"), self.opt_dry_run, "dry-run")
        self._add_option_grid(opts, 1, 0, _("Propagate deletions"), self.opt_delete, "delete")
        # « Détaillée » n'est PAS ici : c'est un contrôle de VUE, qui s'applique
        # aussi bien à la synchro manuelle qu'à l'amorçage et à la
        # réinitialisation. Sa place est dans la barre de la zone de sortie, à
        # côté de « Erreurs seulement ». La laisser parmi les options de synchro
        # manuelle laissait croire qu'elle ne concernait que ce bouton.
        self._adv_visible = False
        self._adv_toggle = ttk.Button(opts, text=_("Advanced options ▾"),
                                      command=self._toggle_advanced, width=20)
        # columnspan=2 : le bouton (large) ne force PAS la largeur de la colonne 0,
        # pour que les « ? » restent alignés juste après les cases.
        self._adv_toggle.grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 0))
        self._adv_widgets = self._add_option_grid(
            opts, 4, 0, _("SHA1 check"), self.opt_verify_hash, "verify-hash",
            return_widgets=True)
        for w in self._adv_widgets:
            w.grid_remove()   # réserve la géométrie sans afficher

        # Encadré Cache — SÉPARÉ de la synchronisation manuelle. Ces passages sont
        # TOUJOURS réels et pilotés par la config de chaque mapping ; les options
        # de la synchro manuelle (dry-run, suppressions) ne s'y appliquent PAS —
        # d'où l'encadré distinct et la légende explicite. Packé après run_frame
        # (side=bottom) : apparaît JUSTE AU-DESSUS de « Synchronisation manuelle ».
        cache_frame = ttk.LabelFrame(self, text=_("Cache"), padding=8)
        cache_frame.pack(side="bottom", fill="x", padx=8, pady=(0, 4))
        ttk.Label(cache_frame, wraplength=900, justify="left",
                  text=_("Real pass, driven by each mapping's own settings — "
                         "the Test (dry-run) option does not apply here.")
                  ).pack(side="top", anchor="w", pady=(0, 4))
        cache_actions = ttk.Frame(cache_frame)
        cache_actions.pack(side="top", fill="x")
        self.prime_button = ttk.Button(cache_actions, text=_("🌱 Prime cache"),
                                       command=self.on_prime_cache)
        self.prime_button.pack(side="left", padx=2)
        self.reset_button = ttk.Button(cache_actions, text=_("♻ Reset mapping"),
                                       command=self.on_reset_mapping)
        self.reset_button.pack(side="left", padx=2)
        self.changes_button = ttk.Button(cache_actions,
                                         text=_("🔎 Changes on Proton…"),
                                         command=self.on_proton_changes)
        self.changes_button.pack(side="left", padx=2)
        # Arrêter PROPRE à la boîte Cache : actif seulement pendant un amorçage /
        # une réinitialisation. Appelle le même on_stop_sync (le process est
        # partagé : self.sync_process). Placé ICI pour que l'utilisateur trouve
        # l'arrêt là où il a lancé l'action, malgré la séparation en deux boîtes.
        self.cache_stop_button = ttk.Button(cache_actions, text=_("⏹ Stop"),
                                            command=self.on_stop_sync, state="disabled")
        self.cache_stop_button.pack(side="left", padx=2)

        # --- Zone centrale partagée : tableau (haut) + sortie (bas) ---
        # Un PanedWindow vertical laisse l'utilisateur ajuster la répartition
        # en glissant la poignée, et garantit que les deux zones restent visibles.
        paned = tk.PanedWindow(self, orient="vertical", sashwidth=6,
                               sashrelief="raised", opaqueresize=True,
                               borderwidth=0)
        paned.pack(side="top", fill="both", expand=True, padx=8, pady=(0, 4))

        # Tableau des mappings (panneau du haut)
        tree_frame = ttk.Frame(paned)
        columns = ("state", "watch", "type", "del", "rev", "source", "dest_parent",
                   "exclusions")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", selectmode="extended")
        self.tree.heading("state", text=_("Ready"))
        self.tree.heading("watch", text=_("Tracking"))
        self.tree.heading("type", text=_("Type"))
        self.tree.heading("del", text="🗑")
        self.tree.heading("rev", text="↺")
        self.tree.heading("source", text=_("Source (local)"))
        self.tree.heading("dest_parent", text=_("Destination (parent folder on Proton Drive)"))
        self.tree.heading("exclusions", text=_("Mapping exclusions"))
        self.tree.column("state", width=48, anchor="center")
        self.tree.column("watch", width=48, anchor="center")
        self.tree.column("type", width=55, anchor="w")
        self.tree.column("del", width=34, anchor="center")
        # Colonne « révisions » : VIDE dans le cas courant (mode remplacement),
        # donc aucune surcharge visuelle pour la majorité des mappings. Étroite
        # pour ne pas élargir une fenêtre déjà chargée — l'autre poste a un
        # écran plus petit. Le glyphe ↺ a été validé avec test_glyphes.py : il
        # reste net en petite taille (contrairement à 📚 ou 🗂, qui deviennent
        # une tache), et il est déjà employé ailleurs dans le projet.
        self.tree.column("rev", width=34, anchor="center")
        self.tree.column("source", width=330)
        self.tree.column("dest_parent", width=310)
        self.tree.column("exclusions", width=150)
        # Largeur des colonnes étroites ajustée au CONTENU réel (en-tête + valeurs)
        # mesuré dans la langue active, et figée (stretch=False) : elles ne s'étirent
        # plus à l'agrandissement — seules Source/Destination absorbent la place —
        # mais restent redimensionnables à la main.
        self._autosize_fixed_columns()
        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        # Ligne entière colorée tant que le mapping est marqué ♻ : un dossier
        # Proton disparu, à la corbeille ou déplacé. Une ligne de journal passe
        # vite quand on n'est pas devant l'écran ; la couleur reste, et s'en va
        # d'elle-même quand le problème est réglé. (Tk ne colore pas une case
        # seule, et n'affiche pas les emojis en couleur.)
        self.tree.tag_configure(ATTENTION_TAG, background=ATTENTION_BG)
        self.tree.tag_configure(CHANGED_TAG, background=CHANGED_BG)
        self.tree.bind("<Double-1>", lambda e: self.on_edit_mapping())
        self.tree.bind("<<TreeviewSelect>>", self._on_mapping_select)
        self.tree.bind("<Control-a>", self._select_all_rows)
        self.tree.bind("<Control-A>", self._select_all_rows)
        paned.add(tree_frame, minsize=96, stretch="always")

        # Zone de sortie en direct (panneau du bas)
        out_frame = ttk.LabelFrame(paned, text=_("Sync output"), padding=4)
        # Barre de contrôles de VUE de la sortie PARTAGÉE (s'applique aux DEUX
        # groupes : synchro manuelle ET cache). D'où sa place ICI, avec la sortie,
        # plutôt que sous « Synchronisation manuelle ».
        out_toolbar = ttk.Frame(out_frame)
        out_toolbar.pack(side="top", fill="x", pady=(0, 3))
        # Ordre voulu : du plus large au plus restrictif — « Détaillée » ouvre le
        # flux, « Erreurs seulement » le referme sur les problèmes.
        ttk.Checkbutton(out_toolbar, text=_("Verbose"),
                        variable=self.opt_verbose).pack(side="left", padx=(2, 4))
        ttk.Button(out_toolbar, text="?", width=2,
                   command=lambda: self._show_help("verbose")).pack(side="left")
        ttk.Checkbutton(out_toolbar, text=_("❗ Errors only"),
                        variable=self.opt_errors_only,
                        command=self._reapply_output_filter).pack(side="left", padx=(12, 16))
        ttk.Button(out_toolbar, text=_("🧹 Clear output"),
                   command=self.on_clear_output).pack(side="left", padx=2)
        self.output = scrolledtext.ScrolledText(out_frame, height=10, wrap="none",
                                                font=("monospace", 9), state="disabled")
        self.output.pack(side="top", fill="both", expand=True)

        # Barre de progression (Temps 1) : zone SÉPARÉE sous le journal. Affiche
        # l'envoi en cours (nb de fichiers + taille) sans se noyer dans le flux
        # de lignes. Masquée au repos. Alimentée par les lignes @@PROGRESS
        # émises par le moteur (interceptées, jamais écrites au journal).
        self.progress_frame = ttk.Frame(out_frame)
        # (pack fait/défait dynamiquement : caché au repos)
        # Indicateur d'envoi DISCRET : texte seul, pas de barre animée
        # « balayante » (jugée agressante visuellement). Affiche « ⬆ Envoi en
        # cours — N fichiers, X Go » pendant un envoi, masqué au repos.
        self.progress_label = ttk.Label(self.progress_frame, text="", font=("", 9),
                                         anchor="w")
        self.progress_label.pack(side="left", fill="x", expand=True, padx=(2, 0))
        self._progress_active = False

        # minsize 140 : la sortie porte AUSSI le titre de l'encadré et la barre
        # « Erreurs seules / Effacer » ; 76 px ne laissaient qu'~1-2 lignes de texte
        # (zone écrasée quand on agrandit le tableau). 140 px ≈ 5 lignes utiles.
        # Avec le tableau (96), le minimum total reste compatible basse résolution.
        paned.add(out_frame, minsize=140, stretch="always")

        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _autosize_fixed_columns(self):
        """Ajuste Prêt / Type / Corbeille / Exclusions à la largeur de LEUR contenu
        (en-tête traduit + valeurs possibles), mesurée avec les vraies polices, et
        les fige (stretch=False) pour qu'elles ne s'étirent plus à l'agrandissement.
        Le redimensionnement manuel reste possible. Recalculé dans la langue active
        au démarrage (un changement de langue impose de toute façon un redémarrage),
        donc jamais tronqué ni gonflé quelle que soit la langue. Source/Destination
        restent élastiques et absorbent l'agrandissement.

        Robustesse Tk 8.6 (segfault Tk_FreeFont) : cette méthode ne crée JAMAIS
        de police jetable et ne mesure JAMAIS d'emoji.
          * Polices : uniquement via nametofont() -> objets à delete_font=False,
            dont le __del__ n'appelle pas « font delete ». On évite ainsi le
            chemin tkfont.Font(font=spec) (delete_font=True), dont la libération
            au ramasse-miettes peut planter dans Tk_FreeFont sur certaines libs
            Tk 8.6 (Ubuntu 22.04 notamment).
          * Emoji : mesurer un glyphe couleur (✅ ⏳ ⛔ 🗑) force le chargement
            d'une police emoji couleur via fontconfig ; sa libération est le
            déclencheur observé du segfault. Les colonnes à glyphe (Prêt,
            Corbeille) ne mesurent donc aucun emoji — ni en valeur, ni en
            en-tête — et dérivent leur largeur d'un proxy neutre « MM »,
            relatif au DPI/scaling, assez large pour un glyphe unique.
        Compromis assumé : on n'interroge plus la police exacte surchargée par
        le thème pour le Treeview ; on prend les polices nommées standard. En
        pratique, avec le PAD de respiration, aucune troncature en 6 langues."""
        import tkinter.font as tkfont

        # Uniquement des références nommées (delete_font=False -> pas de
        # « font delete » au GC, donc aucun Tk_FreeFont déclenché par cette
        # méthode). Repli tolérant sur TkDefaultFont si un nom manque.
        def _named(name):
            try:
                return tkfont.nametofont(name)
            except Exception:
                return tkfont.nametofont("TkDefaultFont")

        hfont = _named("TkHeadingFont")   # police des en-têtes (souvent grasse)
        cfont = _named("TkDefaultFont")   # police des cellules
        PAD = 30   # bordures + indicateur de tri + respiration (espace libre)

        # Largeur d'un glyphe unique SANS mesurer d'emoji : proxy neutre « MM »
        # (deux capitales), toujours >= la largeur rendue d'un seul glyphe.
        GLYPH = cfont.measure("MM")

        def fit(col, samples, header_is_glyph=False, values_are_glyph=False,
                glyph_count=1):
            """Largeur = max(en-tête, échantillons TEXTE, réserve glyphe).
            `samples` ne doit contenir que du texte garanti sans emoji.
            header_is_glyph / values_are_glyph : réservent GLYPH au lieu de
            mesurer l'emoji correspondant (en-tête et/ou valeurs)."""
            w = 0
            if header_is_glyph:
                w = max(w, GLYPH)   # en-tête emoji : jamais mesuré
            else:
                w = max(w, hfont.measure(self.tree.heading(col)["text"]))
            if values_are_glyph:
                # valeurs emoji : jamais mesurées ; « ✅✅ » en compte deux.
                w = max(w, GLYPH * glyph_count)
            for s in samples:
                if s:
                    w = max(w, cfont.measure(s))
            self.tree.column(col, width=w + PAD, stretch=False)

        # Prêt : en-tête texte traduit (mesuré), valeurs = glyphes (proxy).
        fit("state", [], values_are_glyph=True, glyph_count=2)
        # Suivi : même traitement, une seule valeur glyphe (✅, ⏳) ou « — ».
        fit("watch", ["—"], values_are_glyph=True)
        # Type : en-tête + valeurs = texte traduit, mesuré normalement.
        fit("type",  [_("Folder"), _("File")])
        # Corbeille : en-tête ET valeurs = glyphes (aucune mesure d'emoji).
        fit("del",   [], header_is_glyph=True, values_are_glyph=True)
        # Révisions : même traitement. À défaut de passer par fit(), la colonne
        # garderait stretch=True par défaut et s'étirerait à l'agrandissement,
        # au détriment des colonnes de chemins — alors qu'elle ne contient
        # jamais qu'un seul glyphe (↺ ou ⚠), voire rien.
        fit("rev",   [], header_is_glyph=True, values_are_glyph=True)
        # Exclusions : en-tête + valeurs = texte (le « — » est un tiret, pas un
        # emoji : mesuré sans risque).
        fit("exclusions", ["—", _("{n} name(s), {m} pattern(s)").format(n=99, m=99)])
        # Colonnes de chemins : élastiques (absorbent l'agrandissement).
        self.tree.column("source", stretch=True)
        self.tree.column("dest_parent", stretch=True)

    def _add_option_grid(self, parent, row, col, label, var, help_key,
                         return_widgets=False):
        """Variante de _add_option en GRILLE : place la case à `row,col` et son
        bouton « ? » à `row,col+1`, avec un petit espace à droite. Permet
        d'aligner verticalement les « ? » de plusieurs rangées. Si
        return_widgets, renvoie (case, aide) pour pouvoir les masquer/réafficher
        (grid_remove/grid) tout en réservant leur place dans la grille."""
        cb = ttk.Checkbutton(parent, text=label, variable=var)
        cb.grid(row=row, column=col, sticky="w", pady=1)
        btn = ttk.Button(parent, text="?", width=2,
                         command=lambda k=help_key: self._show_help(k))
        btn.grid(row=row, column=col + 1, sticky="w", padx=(2, 16))
        if return_widgets:
            return (cb, btn)

    def _toggle_advanced(self):
        """Affiche/masque les options avancées (SHA1). La rangée est TOUJOURS
        réservée dans la grille (place occupée en permanence) : on ne fait
        qu'afficher (grid) ou masquer (grid_remove) les widgets, sans changer la
        hauteur de la fenêtre. Le libellé du bouton suit l'état (▾/▴)."""
        self._adv_visible = not self._adv_visible
        if self._adv_visible:
            for w in self._adv_widgets:
                w.grid()
            self._adv_toggle.config(text=_("Advanced options ▴"))
        else:
            for w in self._adv_widgets:
                w.grid_remove()
            self._adv_toggle.config(text=_("Advanced options ▾"))

    def _add_option(self, parent, label, var, help_key):
        """Ajoute une case à cocher suivie d'un petit bouton « ? » d'aide."""
        cell = ttk.Frame(parent)
        cell.pack(side="left", padx=(0, 16))
        ttk.Checkbutton(cell, text=label, variable=var).pack(side="left")
        ttk.Button(cell, text="?", width=2,
                   command=lambda k=help_key: self._show_help(k)).pack(side="left", padx=(2, 0))

    def _show_help(self, help_key, parent=None):
        """Affiche l'aide « ? ». `parent` : fenêtre au-dessus de laquelle la boîte
        doit apparaître — INDISPENSABLE quand l'appel vient d'un dialogue modal
        (grab_set), sinon la boîte, transient de la fenêtre principale, s'empile
        SOUS le dialogue (bug constaté dans Configuration)."""
        text = OPTION_HELP.get(help_key) or CONFIG_HELP.get(help_key) or _("(no help)")
        # Chaque aide commence par son titre lisible, suivi d'une ligne vide :
        # il devient le titre de la fenêtre (au lieu de la clé interne) et
        # n'est plus répété en tête du texte.
        head, sep, body = text.partition("\n\n")
        if sep and head.strip() and "\n" not in head:
            dlg_info(parent or self, body, title=_("Help — ") + head.strip())
        else:
            dlg_info(parent or self, text, title=_("Help"))

    def _update_title(self):
        name = os.path.basename(self.config_path) if self.config_path else _("(new file)")
        star = " *" if self.dirty else ""
        self.title(f"{APP_TITLE} — {name}{star}")

    def _refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        counts = self._alert_counts()
        watch = self._watch_states()
        for i, m in enumerate(self.mappings):
            label = _("Folder") if m["type"] == "folder" else _("File")
            if sync_mode(m) == "twoway":
                label += " ⇄"
            excl = m.get("exclusions") or {}
            n_names = len(excl.get("names", []) or [])
            n_pat = len(excl.get("patterns", []) or [])
            if n_names or n_pat:
                excl_txt = _("{n} name(s), {m} pattern(s)").format(n=n_names, m=n_pat)
            else:
                excl_txt = "—"
            # Symbole de suppression discret :
            #   (vide)  -> additif, pas de suppression
            #   🗑      -> suppression vers corbeille
            #   ⛔      -> suppression définitive
            if m.get("allow_delete"):
                # ⚠ et non ⛔ pour un mapping resté en « définitif » : le réglage
                # n'est PLUS honoré (le CLI ne le permet plus de façon fiable),
                # la suppression se fait vers la corbeille. Garder ⛔ ferait
                # croire à un comportement qui n'a plus lieu.
                del_sym = "🗑"   # plus de mode « définitif » honoré : toujours la corbeille
            else:
                del_sym = ""
            # Symbole de révision :
            #   (vide)  -> remplacement (défaut) : l'ancienne version va à la corbeille
            #   ↺       -> révisions demandées ET le CLI sait les créer
            #   ⚠       -> révisions demandées mais CLI trop ancien : le passage
            #              se fera en remplacement (réglage conservé, pas perdu)
            if m.get("conflict_mode") == "revision":
                rev_sym = "↺" if self._cli_supports_revisions() else "⚠"
            else:
                rev_sym = ""
            state_sym = self._mapping_state_symbol(m)
            self.tree.insert("", "end", iid=str(i),
                             values=(state_sym, self._watch_symbol(m, watch),
                                     label, del_sym, rev_sym,
                                     m["source"], m["dest_parent"], excl_txt),
                             tags=row_tags(state_sym,
                                           bool(self._changes_count(m, counts))))
        # Un mapping deux sens ajouté, retiré ou changé de mode : la ligne de la
        # sonde suit la liste. Pas encore pendant la construction de la fenêtre
        # (la ligne n'existe pas) : l'ouverture du fichier s'en charge.
        if getattr(self, "_probe_lock", None) is not None:
            self._refresh_probe_line()

    # ---------- Indicateur d'état « prêt pour le temps réel » (✅/⏳) ----------
    def _select_all_rows(self, _event=None):
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def _read_cache_data(self):
        """Contenu du cache du fichier de mappings actif (dict), ou {} si absent.
        MÉMOÏSÉ par le compteur d'écritures du cache (local_cache.change_stamp) :
        on ne relit QUE si le moteur ou l'éditeur a écrit depuis.
        Crucial pendant l'amorçage — sinon un json.load du gros cache à chaque tick
        (1,5 s) sur le thread principal fige l'UI (sortie qui ne défile plus). Le
        moteur écrit le cache ~toutes les 10 s (atomique), donc en pratique on ne
        parse plus qu'~1×/10 s au lieu de 2×/1,5 s."""
        if not self.config_path:
            return {}
        path = self.config_path
        stamp = local_cache.change_stamp(path, self._cache_dir())
        if stamp is None:
            self._cache_memo = None
            return {}
        memo = getattr(self, "_cache_memo", None)
        if memo is not None and memo[0] == path and memo[1] == stamp:
            return memo[2]
        data = local_cache.read_all(path, self._cache_dir()) or {}
        self._cache_memo = (path, stamp, data)
        return data

    @staticmethod
    def _cache_dir():
        return (appconfig.CACHE_DIR if _HAS_CONFIG
                else os.path.expanduser("~/.proton-drive-sync/cache"))

    def _effective_excl_fingerprint(self, mapping):
        """Empreinte d'exclusions EFFECTIVE COURANTE (globales + propres au mapping),
        calculée avec la MÊME logique que le moteur (classe Exclusions réutilisée,
        aucune duplication). None si aucune exclusion effective. Sert à l'option (b)
        de l'indicateur : détecter qu'un changement d'exclusions a périmé la
        consolidation, sans attendre qu'un passage réécrive le cache."""
        if _PS_EXCL is None:
            return None
        try:
            g = _PS_EXCL(self.global_exclusions.get("names"),
                         self.global_exclusions.get("patterns"))
            ex = mapping.get("exclusions") or {}
            local = _PS_EXCL(ex.get("names"), ex.get("patterns"))
            eff = g.merged_with(local)
            return eff.fingerprint() if eff else None
        except Exception:
            return None

    def _cli_supports_revisions(self):
        """Le CLI installé sait-il créer des révisions (>= 0.8.0) ?

        Délègue à `proton_sync.cli_supports_revisions()` : la LOGIQUE DE VERSION
        vit dans le moteur et n'est jamais réimplémentée ici — sinon les deux
        divergeraient au premier changement de seuil. Le moteur mémorise la
        version sur disque, l'appel est donc bon marché même répété par ligne
        du tableau.

        Moteur absent -> False, le choix conservateur : on affiche l'avertissement
        plutôt que de laisser croire que les révisions seront créées.
        """
        if not _HAS_ENGINE:
            return False
        try:
            return bool(_ENGINE.cli_supports_revisions())
        except Exception:
            return False

    def _sha1_verified_at(self, mapping, cache_data=None):
        """Horodatage de la dernière vérification SHA1 notée par le moteur pour
        ce mapping (clé __meta__/sha1_verified du cache), ou None."""
        data = cache_data if cache_data is not None else self._read_cache_data()
        meta = data.get("__meta__")
        verified = meta.get("sha1_verified") if isinstance(meta, dict) else None
        if not isinstance(verified, dict):
            return None
        when = verified.get(os.path.normpath(mapping.get("source", "")))
        return when if isinstance(when, (int, float)) else None

    def _on_mapping_select(self, _event=None):
        """Une seule ligne choisie : dire dans la barre d'état si son contenu a
        été vérifié par SHA1, et quand. Rien pour un mapping pas encore prêt
        (⏳) ni pour un mapping de type fichier (—)."""
        sel = self.tree.selection()
        if len(sel) != 1:
            return
        try:
            m = self.mappings[int(sel[0])]
        except (ValueError, IndexError):
            return
        data = self._read_cache_data()
        symbol = self._mapping_state_symbol(m, data)
        changed = self._changes_count(m, self._alert_counts())
        if changed and symbol != "♻":
            self.status.set(_("{n} change(s) made on Proton by something else "
                              "than this application — “🔎 Changes on Proton…” "
                              "shows them.").format(n=changed))
        elif symbol == "✅✅":
            when = self._sha1_verified_at(m, data)
            self.status.set(_("Content checked by SHA1 on {date}.").format(
                date=time.strftime("%Y-%m-%d %H:%M", time.localtime(when))))
        elif symbol == "✅" and sync_mode(m) != "twoway":
            self.status.set(_("No SHA1 content check on record for this mapping."))
        elif symbol == "♻":
            self.status.set(self._reset_reason(m, data))

    @staticmethod
    def _dest_missing_mark(mapping, cache_data):
        """La marque ♻ que le moteur a posée sur un mapping à sens unique
        (clé __meta__/dest_missing du cache), si elle vise sa destination
        ACTUELLE : changer la destination la rend caduque. Sinon None."""
        meta = cache_data.get("__meta__") if isinstance(cache_data, dict) else None
        marks = meta.get("dest_missing") if isinstance(meta, dict) else None
        source = mapping.get("source") or ""
        entry = (marks.get(os.path.normpath(source))
                 if isinstance(marks, dict) and source else None)
        if not isinstance(entry, dict):
            return None
        remote = ((mapping.get("dest_parent") or "").rstrip("/") + "/"
                  + os.path.basename(source.rstrip("/")))
        return entry if entry.get("remote") == remote else None

    def _reset_reason(self, mapping, cache_data=None):
        """La phrase de la barre d'état pour un mapping marqué ♻ : ce qui est
        arrivé à son dossier Proton, et comment en sortir."""
        data = cache_data if cache_data is not None else self._read_cache_data()
        mark = (self._dest_missing_mark(mapping, data)
                if sync_mode(mapping) != "twoway" else None)
        missing = mark.get("missing") if mark else None
        now_at = mark.get("now_at") if mark else None
        if missing == "trashed":
            return _("The Proton folder of this mapping is in the Proton trash: "
                     "restore it from there, or “♻ Reset mapping” recreates it "
                     "from the files here.")
        if missing == "moved" and isinstance(now_at, str) and now_at:
            name = os.path.basename((mapping.get("source") or "").rstrip("/"))
            if now_at.rstrip("/").rsplit("/", 1)[-1] == name:
                return _("The Proton folder of this mapping was moved: it is now "
                         "{n}. Set the destination to {d} to go on backing up "
                         "into it, or “♻ Reset mapping” recreates it where it "
                         "was.").format(
                             n=now_at, d=now_at.rstrip("/").rsplit("/", 1)[0] or "/")
            return _("The Proton folder of this mapping was moved and renamed: "
                     "it is now {n}. Rename it back to {f} on Proton, or “♻ "
                     "Reset mapping” recreates it where it was.").format(
                         n=now_at, f=name)
        if missing == "moved":
            return _("The Proton folder of this mapping was moved out of “My "
                     "files”: move it back, or “♻ Reset mapping” recreates it "
                     "where it was.")
        return _("The Proton folder of this mapping no longer exists: "
                 "“♻ Reset mapping” recreates it from the files here.")

    def _mapping_state_symbol(self, mapping, cache_data=None):
        """✅ si le mapping est PRÊT pour le temps réel (racine subtree_complete ET
        empreinte d'exclusions courante == celle stockée), sinon ⏳ ; ✅✅ quand,
        en plus, son contenu a été vérifié par SHA1 (noté par le moteur). Les
        mappings de type 'file' n'ont pas d'arbre à analyser -> pas d'indicateur (—).

        Deux sens : la même règle que le compte « prêts pour le temps réel »
        (realtime_manager.mappings_ready_count) — prêt quand la sonde des
        événements le suit (✅), sinon ⏳ ; ♻ quand le dernier passage a trouvé
        son dossier Proton disparu (sortie : « Réinitialiser »)."""
        if mapping.get("type") != "folder":
            return "—"
        if sync_mode(mapping) == "twoway":
            return self._twoway_state_symbol(mapping, cache_data)
        data = cache_data if cache_data is not None else self._read_cache_data()
        if self._dest_missing_mark(mapping, data):
            return "♻"
        src = os.path.normpath(mapping.get("source", ""))
        entry = data.get(src)
        if not isinstance(entry, dict) or not entry.get("subtree_complete"):
            return "⏳"
        # (b) l'empreinte d'exclusions courante correspond-elle à celle consolidée ?
        sig = entry.get("sig")
        cached_fp = sig.get("excl") if isinstance(sig, dict) else None
        if self._effective_excl_fingerprint(mapping) != cached_fp:
            return "⏳"
        return "✅✅" if self._sha1_verified_at(mapping, data) is not None else "✅"

    def _twoway_state_symbol(self, mapping, cache_data=None):
        if _TWE is None or not self.config_path or not mapping.get("source"):
            return "—"
        try:
            if _TW is not None and _TW.needs_reset(self.config_path,
                                                   mapping["source"]):
                return "♻"
            if not _TWE.has_state(mapping, self.config_path):
                return "⏳"
            return ("✅✅" if self._sha1_verified_at(mapping, cache_data) is not None
                    else "✅")
        except Exception:
            return "—"

    def _refresh_state_column(self):
        """Recalcule et met à jour la seule colonne d'état de chaque ligne (léger :
        lit le cache une fois). Appelé sur événements clés, pendant l'amorçage, et
        périodiquement (filet pour les changements externes)."""
        if not self.tree.get_children():
            return
        data = self._read_cache_data()
        counts = self._alert_counts()
        watch = self._watch_states()
        for i, m in enumerate(self.mappings):
            iid = str(i)
            if self.tree.exists(iid):
                symbol = self._mapping_state_symbol(m, data)
                self.tree.set(iid, "state", symbol)
                self.tree.set(iid, "watch", self._watch_symbol(m, watch))
                self.tree.item(iid, tags=row_tags(
                    symbol, bool(self._changes_count(m, counts))))

    # ── Changements faits sur Proton ailleurs que par l'application ────────

    def _sync_db_path(self):
        """La base de synchro du fichier de mappings ouvert, si elle existe
        (l'éditeur ne la crée jamais : c'est le moteur qui la remplit)."""
        if _SDB is None or not self.config_path:
            return None
        try:
            path = _SDB.database_path(self.config_path)
        except Exception:
            return None
        return path if os.path.isfile(path) else None

    def _alert_counts(self):
        """{dossier Proton d'un mapping: nombre de changements faits ailleurs},
        lu une fois. Vide sans base, ou à la moindre erreur de lecture."""
        path = self._sync_db_path()
        if path is None:
            return {}
        try:
            with _SDB.SyncDB(path) as db:
                return db.alert_counts()
        except Exception:
            return {}

    def _watch_states(self):
        """{dossier Proton d'un mapping à sens unique: nombre de dossiers pas
        encore vérifiés, ou None quand le flux d'événements n'est pas suivi},
        lu une fois pour toute la liste. Vide sans base, ou à la moindre
        erreur de lecture : la colonne « Suivi » affiche alors « — »."""
        path = self._sync_db_path()
        if path is None:
            return {}
        out = {}
        try:
            with _SDB.SyncDB(path) as db:
                for m in self.mappings:
                    if m.get("type") != "folder" or sync_mode(m) == "twoway":
                        continue
                    root = mapping_remote_root(m)
                    if root and root not in out:
                        folders, since = db.unverified_folders(
                            root, self._excluded_test(m))
                        out[root] = None if since is None else len(folders)
        except Exception:
            return {}
        return out

    def _excluded_test(self, mapping):
        """Le test d'exclusion d'un nom pour ce mapping (globales + propres),
        celui du moteur : un dossier exclu n'est jamais relu par un passage,
        il ne compte donc pas parmi les dossiers à vérifier. None si les
        exclusions ne peuvent être calculées."""
        if _PS_EXCL is None or _ENGINE is None:
            return None
        try:
            g = _PS_EXCL(self.global_exclusions.get("names"),
                         self.global_exclusions.get("patterns"))
            ex = mapping.get("exclusions") or {}
            eff = g.merged_with(_PS_EXCL(ex.get("names"), ex.get("patterns")))
            return lambda name: _ENGINE._name_excluded(eff, name)
        except Exception:
            return None

    @staticmethod
    def _watch_symbol(mapping, states):
        """Colonne « Suivi » : l'image de Proton que garde la base pour ce
        mapping. ✅ complète (tout dossier relu depuis que le flux est suivi :
        un changement fait ailleurs sera vu) ; ⏳ incomplète (des dossiers
        restent à vérifier) ; — sans objet (mapping fichier ou deux sens,
        flux non suivi, base absente). Un état, pas une alerte : aucune
        couleur de ligne (la couleur est réservée à ce qui ne va pas)."""
        if mapping.get("type") != "folder" or sync_mode(mapping) == "twoway":
            return "—"
        count = states.get(mapping_remote_root(mapping)) if states else None
        if count is None:
            return "—"
        return "⏳" if count else "✅"

    @staticmethod
    def _changes_count(mapping, counts):
        if (not counts or mapping.get("type") != "folder"
                or sync_mode(mapping) == "twoway"):
            return 0
        return counts.get(mapping_remote_root(mapping), 0)

    def on_proton_changes(self):
        """Ouvre la liste des changements faits sur Proton ailleurs que par
        l'application, pour le mapping sélectionné (envoi seul, dossier)."""
        sel = self.tree.selection()
        mapping = None
        if len(sel) == 1:
            try:
                mapping = self.mappings[int(sel[0])]
            except (ValueError, IndexError):
                mapping = None
        if (mapping is None or mapping.get("type") != "folder"
                or sync_mode(mapping) == "twoway"):
            dlg_info(self, _("Select one one-way folder mapping first."),
                     title=_("Changes on Proton"))
            return
        ProtonChangesDialog(self, mapping, self._sync_db_path(),
                            self._excluded_test(mapping))

    def on_verify_mapping(self, source):
        """Relit tout le dossier Proton d'un mapping (passage réel, comme
        l'amorçage, en ignorant le cache) : ses dossiers non vérifiés le
        redeviennent. Mêmes préalables et même orchestration que l'amorçage."""
        if not self.config_path:
            dlg_info(self, _("Open or save a mappings file first."), title=_("No file"))
            return
        if self.sync_process and self.sync_process.poll() is None:
            dlg_info(self, _("A sync is already running."), title=_("Already running"))
            return
        if not os.path.exists(DEFAULT_ENGINE):
            dlg_error(self, _("The engine was not found at:\n{p}").format(p=DEFAULT_ENGINE),
                      title=_("Engine not found"))
            return
        if not dlg_confirm(
                self,
                _("This is a REAL pass, not a test: the folders of this mapping "
                  "that are not verified yet are read again on Proton, as for "
                  "priming, and the mapping's own settings apply (a mirror "
                  "mapping reconciles its destination). It can take a while on a "
                  "large folder; stopped, the check resumes where it was the next "
                  "time.\n\n  • {name}\n\nStart the check?").format(
                      name=os.path.basename(os.path.normpath(source))),
                title=_("Check the mapping"), kind="question",
                ok_text=_("Start the check"), cancel_text=_("Cancel")):
            return
        self.prime_button.configure(state="disabled")
        self.reset_button.configure(state="disabled")
        self.run_button.configure(state="disabled")
        self.cache_stop_button.configure(state="normal")
        self._prime_current = ""
        self._progress_kind = "prime"
        self._prime_running = True
        t = threading.Thread(target=self._prime_thread, args=([source],),
                             kwargs={"verify_pending": True}, daemon=True)
        t.start()
        self._prime_tick()

    def _excl_summary_text(self, ex):
        names = ex.get("names", []) or []
        pats = ex.get("patterns", []) or []
        parts = []
        if names:
            parts.append(_("names: ") + ", ".join(names))
        if pats:
            parts.append(_("patterns: ") + ", ".join(pats))
        return " | ".join(parts) if parts else _("(none)")

    def _update_excl_summary(self):
        txt = self._excl_summary_text(self.global_exclusions)
        self.excl_summary.set(_("🌐 Global exclusions — ") + txt)

    def _set_dirty(self, value=True):
        self.dirty = value
        self._update_title()

    # ---------- Actions fichier ----------
    def on_open(self):
        # B3 : ouvrir un autre fichier remplace le contenu en mémoire — ne pas
        # écraser en silence des modifications non enregistrées (comme le font
        # déjà on_close et on_move_mapping).
        if self.dirty:
            if not dlg_confirm(
                    self,
                    _("Some changes have not been saved. Open another file "
                      "without saving?"),
                    title=_("Unsaved changes"), kind="warning",
                    ok_text=_("Continue"), cancel_text=_("Cancel")):
                return
        path = pick_open_file(self, title=_("Open a mappings file"),
                              initialdir=APP_DIR, json_only=True)
        if path:
            self._load(path)

    def _load(self, path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Deux formats acceptés :
            #  - ancien : liste simple de mappings
            #  - nouveau : objet { exclusions: {...}, mappings: [...] }
            if not isinstance(data, (list, dict)):
                raise ValueError(_("The file must contain a list or an object."))
            # Les entrées deux sens de "sync_mappings" rejoignent la liste, avec
            # leur clé "direction" ; le reste de cette clé reste dans les extras.
            mappings, global_ex, extras = split_loaded(data)
            for entry in mappings:
                if "type" not in entry or "source" not in entry or "dest_parent" not in entry:
                    raise ValueError(_("Each entry must have: type, source, dest_parent."))
            self.mappings = mappings
            self.global_exclusions = global_ex
            self._extra_top = extras
            self.config_path = path
            self._set_dirty(False)
            self._refresh_tree()
            self._update_excl_summary()
            self.status.set(_("Loaded: {p} ({n} entries)").format(p=path, n=len(self.mappings)))
            self._refresh_probe_line()
            self._warn_revisions_unsupported()
            self._warn_permanent_delete_unsupported()
            self._warn_arrival_conflicts()
            self._warn_twoway_conflicts()
            self._warn_cross_file_conflicts()
        except Exception as e:
            dlg_error(self, str(e), title=_("Load error"))

    def _warn_arrival_conflicts(self):
        """Avertit UNE FOIS par chargement si des mappings déposent leur
        contenu dans le même dossier du Drive, ou l'un dans le dossier de
        l'autre. Le moteur retient alors leurs suppressions (il les mettrait à
        la corbeille l'un l'autre) ; les fichiers continuent d'être envoyés.

        Ne bloque rien, ne modifie rien : l'utilisateur corrige quand il veut.
        N'apparaît que s'il y a un conflit."""
        try:
            upload = [m for m in self.mappings if sync_mode(m) == "upload"]
            pairs = arrival_conflicts(upload)
            if not pairs:
                return
            lines = []
            for outer, inner, kind, f_out, f_in in pairs[:10]:
                a = upload[outer].get("source", "?")
                b = upload[inner].get("source", "?")
                if kind == "same":
                    lines.append(_("  • {a}\n    and {b}\n    both arrive in {r}").format(
                        a=a, b=b, r=f_out))
                else:
                    lines.append(_("  • {b}\n    arrives in {r},\n    inside the folder of {a}").format(
                        a=a, b=b, r=f_in))
            liste = "\n\n".join(lines)
            if len(pairs) > 10:
                liste += "\n\n  " + _("…and {n} more").format(n=len(pairs) - 10)
            dlg_warning(self, _(
                "On Proton, some mappings put their content in the same folder, "
                "or one inside the folder of another:\n\n{list}\n\n"
                "When deletions are propagated, the mappings of each pair would send "
                "each other's files to the trash. To prevent that, deletions are not "
                "propagated for these mappings; their files are still sent.\n\n"
                "To fix it, change the destination of one mapping of each pair, "
                "so that each mapping arrives in a folder of its own on Proton."
                ).format(list=liste),
                title=_("Mappings sharing a Proton folder"))
        except Exception:
            # Un avis ne doit jamais empêcher un fichier de se charger.
            pass

    def _warn_twoway_conflicts(self):
        """Avertit au chargement et à l'enregistrement si un mapping deux sens
        chevauche un autre mapping (les six relations de
        mapping_keys.sync_mapping_conflicts). Le mapping reste dans le fichier ;
        le moteur ne le lance pas tant que ce n'est pas corrigé."""
        try:
            lines = twoway_conflict_lines(self.mappings)
            if lines:
                dlg_warning(self, "\n\n".join(lines),
                            title=_("Two-way mappings in conflict"))
        except Exception:
            # Un avis ne doit jamais empêcher un fichier de se charger.
            pass

    def _warn_cross_file_conflicts(self):
        """Avertit UNE FOIS par chargement si des mappings de ce fichier
        arrivent sur Proton dans le même dossier qu'un mapping de l'AUTRE
        fichier en service (planification ou temps réel), ou l'un dans
        l'autre. Le moteur retient leurs suppressions ; rien n'est bloqué.
        Seulement pour un fichier lui-même en service : un fichier en
        préparation est contrôlé à son installation."""
        try:
            running = running_mappings_files()
            if not file_in_service(self.config_path, running):
                return
            # Deux sens : « sync_mappings » des deux fichiers compte aussi.
            found_sync = cross_file_sync_conflicts(self.config_path, self.mappings,
                                                   running)
            if found_sync:
                dlg_warning(self, "\n\n".join(cross_file_sync_lines(found_sync)),
                            title=_("Two-way mappings in conflict with the other file"))
            upload = [m for m in self.mappings if sync_mode(m) == "upload"]
            found = cross_file_conflicts(self.config_path, upload,
                                         self.global_exclusions, running)
            if not found:
                return
            dlg_warning(self, _(
                "The scheduled pass and real time do not use the same mappings "
                "file, and on Proton some mappings of this file put their content "
                "in the same folder as a mapping of the other file, or one inside "
                "the other:\n\n{list}\n\n"
                "When deletions are propagated, each pass would send the other "
                "file's files to the trash. To prevent that, deletions are not "
                "propagated for these mappings; their files are still sent.\n\n"
                "To fix it, change the destination of one mapping of each pair, "
                "or use the same mappings file for both services."
                ).format(list=cross_file_conflict_lines(found, upload)),
                title=_("Mappings sharing a Proton folder with the other file"))
        except Exception:
            # Un avis ne doit jamais empêcher un fichier de se charger.
            pass

    def _warn_permanent_delete_unsupported(self):
        """Avertit UNE FOIS par chargement si des mappings sont encore réglés en
        suppression DÉFINITIVE — réglage que le CLI ne permet plus d'honorer.

        Le réglage n'est pas migré automatiquement : il reste tel que
        l'utilisateur l'a écrit. Mais le lui taire laisserait croire que ses
        suppressions sont définitives alors qu'elles vont à la corbeille.
        """
        try:
            noms = [m.get("source", "?") for m in self.mappings
                    if m.get("delete_mode") == "permanent" and sync_mode(m) == "upload"]
            if not noms:
                return
            liste = "\n".join("  • " + n for n in noms[:10])
            if len(noms) > 10:
                liste += "\n  " + _("…and {n} more").format(n=len(noms) - 10)
            dlg_warning(self, _(
                "{n} mapping(s) are set to PERMANENT deletion:\n\n{list}\n\n"
                "The Proton CLI no longer allows deleting permanently in a "
                "reliable way: it requires going through the trash, where only "
                "the name identifies an item — so the wrong file could be "
                "erased whenever a namesake is there.\n\n"
                "These mappings now delete to the TRASH instead, which stays "
                "reversible. Their setting is kept; switch them to trash mode "
                "to make that explicit."
                ).format(n=len(noms), list=liste),
                title=_("Permanent deletion unavailable"))
        except Exception:
            pass

    def _warn_revisions_unsupported(self):
        """Avertit UNE FOIS par chargement si des mappings demandent les
        révisions alors que le CLI installé ne sait pas les créer.

        N'apparaît QUE dans ce cas : un dialogue affiché quand tout va bien
        finit par être fermé sans être lu, et perdrait son pouvoir d'alerte le
        jour où il compte. Il n'apparaît pas non plus à chaque rafraîchissement
        du tableau — seulement au chargement d'un fichier.

        Ne bloque rien : le passage aura lieu, en mode remplacement.
        """
        try:
            noms = [m.get("source", "?") for m in self.mappings
                    if m.get("conflict_mode") == "revision"]
            if not noms or self._cli_supports_revisions():
                return
            liste = "\n".join("  • " + n for n in noms[:10])
            if len(noms) > 10:
                liste += "\n  " + _("…and {n} more").format(n=len(noms) - 10)
            dlg_warning(self, _(
                "This mappings file has {n} mapping(s) set to keep file "
                "revisions:\n\n{list}\n\n"
                "{why} These mappings will run in REPLACE mode: the previous "
                "version goes to the Proton trash instead of staying attached "
                "to the file.\n\n"
                "Their setting is kept, and revisions already created on Proton "
                "are untouched. Updating the Proton CLI restores the intended "
                "behaviour."
                ).format(n=len(noms), list=liste, why=(
                    _("The installed Proton CLI is too old to create them.")
                    if (_HAS_ENGINE and _ENGINE.cli_version())
                    else _("The Proton CLI version could not be determined, so "
                           "revisions cannot be used."))),
                title=_("Revisions not available"))
        except Exception:
            # Un avis ne doit jamais empêcher un fichier de se charger.
            pass

    def on_save(self):
        if not self.config_path:
            return self.on_save_as()
        self._save(self.config_path)

    def on_save_as(self):
        path = pick_save_file(self, title=_("Save the mappings file"),
                             initialdir=APP_DIR, initialfile="mappings.json")
        if path:
            self._save(path)

    def _save(self, path):
        try:
            # Décider du format de sortie :
            #  - si aucune exclusion (ni globale, ni par mapping), on garde le
            #    format « liste simple » historique (compatibilité maximale).
            #  - sinon, format objet { exclusions, mappings }.
            # Chaque mapping retourne sous sa clé : "mappings" pour les envois,
            # "sync_mappings" pour les deux sens (build_output, mapping_keys.py).
            out = build_output(self.mappings, self.global_exclusions,
                               getattr(self, "_extra_top", None))

            # Écriture ATOMIQUE (tmp + os.replace), comme partout ailleurs dans
            # le projet (cache, déplacement de mapping, .desktop, push NAS). Le
            # fichier de mappings est lu en concurrence par le moteur (timer
            # planifié), le consommateur temps réel (chaque cycle) et le watcher
            # local (ré-scan) : une écriture directe « w » exposait un JSON
            # tronqué en cas de crash/disque plein — et perdait l'original, déjà
            # vidé par l'ouverture en « w ». os.replace est atomique : les lecteurs
            # voient soit l'ancien fichier, soit le nouveau, jamais un état partiel.
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            self.config_path = path
            self._set_dirty(False)
            self.status.set(_("Saved: {p}").format(p=path))
            self._auto_push_mappings(path)
            self._warn_twoway_conflicts()
        except Exception as e:
            dlg_error(self, str(e), title=_("Save error"))

    def _auto_push_mappings(self, path):
        """Pousse automatiquement la copie des mappings vers le NAS après un
        enregistrement (best-effort, dans un thread, sans dialogue). Le watcher
        NAS lit cette copie. Silencieux si le temps réel n'est pas disponible ou
        si le nom ne suit pas la convention mappings-<user>.json."""
        if not _HAS_REALTIME:
            return
        base = os.path.basename(path)
        if not (base.startswith("mappings-") and base.endswith(".json")):
            return

        def work():
            try:
                ok, msg = realtime_manager.push_mappings_to_nas(path)
            except Exception as e:
                ok, msg = False, _("NAS push failed: {e}").format(e=e)
            # Mise à jour de la barre d'état sur le thread Tk ; pas de modale pour
            # ne pas interrompre le flux d'enregistrement. La dérive (fenêtre
            # Temps réel) reflète l'état réel.
            self._ui(lambda: self.status.set(
                _("Saved and pushed to the NAS: {base}").format(base=base) if ok
                else _("Saved: {base}  —  {msg}").format(base=base, msg=msg)))
        threading.Thread(target=work, daemon=True).start()

    def on_close(self):
        # Recueillir TOUTES les confirmations AVANT d'agir : sinon, se raviser à
        # la 2e question (modifs non enregistrées) laissait la fenêtre ouverte
        # mais la synchro DÉJÀ tuée pour rien. On tue donc la synchro seulement
        # une fois toutes les confirmations obtenues.
        sync_running = bool(self.sync_process and self.sync_process.poll() is None)
        if sync_running:
            if not dlg_confirm(
                self,
                _("A sync is currently running. Quitting will interrupt it. Continue?"),
                title=_("Sync in progress"), kind="warning",
                ok_text=_("Quit"), cancel_text=_("Cancel")):
                return
        if self.dirty:
            if not dlg_confirm(
                self,
                _("Some changes have not been saved. Quit without saving?"),
                title=_("Unsaved changes"), kind="warning",
                ok_text=_("Quit without saving"), cancel_text=_("Cancel")):
                return
        if sync_running:
            self.on_stop_sync()
        self.destroy()

    # ---------- Actions mapping ----------
    def _mapping_dialog(self, kind, mapping=None):
        """Dialogue unifié d'ajout/modification d'un mapping.

        `kind` : "folder" ou "file" (ignoré si `mapping` est fourni — on garde
                 alors son type existant).
        `mapping` : si fourni, on édite ce mapping ; sinon, création.

        Retourne un dict mapping complet, ou None si annulé.
        """
        is_edit = mapping is not None
        m_type = mapping["type"] if is_edit else kind

        dlg = tk.Toplevel(self)
        # Règle « fenêtres sans saut » : le dialogue est construit CACHÉ, puis
        # affiché une seule fois, taille ET position posées ensemble (voir
        # show_dialog en fin de méthode). Affiché d'emblée, il était peint à
        # moitié construit, puis redimensionné une fois visible — et le
        # gestionnaire de fenêtres (Cinnamon) le replaçait alors dans le coin.
        dlg.withdraw()
        dlg.title(_("Edit mapping") if is_edit else
                  (_("Add a folder") if m_type == "folder" else _("Add a file")))
        dlg.minsize(620, 520)
        dlg.transient(self)
        # Taille suivie ici : winfo_width()/winfo_height() valent 1 tant que la
        # fenêtre est cachée. 680 × 560 = taille d'origine ; fit_height() ne fait
        # que l'agrandir.
        dlg_size = [680, 560]

        result = {"value": None}

        # Boutons en bas, réservés en premier pour ne jamais être tronqués.
        btns = ttk.Frame(dlg, padding=8)
        btns.pack(side="bottom", fill="x")

        body = ttk.Frame(dlg, padding=10)
        body.pack(side="top", fill="both", expand=True)

        # --- Source ---
        ttk.Label(body, text=_("Source (local)"), font=("", 10, "bold")).pack(anchor="w")
        src_row = ttk.Frame(body)
        src_row.pack(fill="x", pady=(2, 8))
        src_var = tk.StringVar(value=mapping["source"] if is_edit else "")
        src_entry = ttk.Entry(src_row, textvariable=src_var)
        src_entry.pack(side="left", fill="x", expand=True)

        def browse():
            if m_type == "folder":
                p = pick_directory(dlg, title=_("Choose a source folder"),
                                   initialdir="/media")
            else:
                p = pick_open_file(dlg, title=_("Choose a source file"),
                                   initialdir="/media", json_only=False)
            if p:
                src_var.set(p)
                detect_and_show()

        ttk.Button(src_row, text=_("Browse…"), command=browse).pack(side="left", padx=(6, 0))

        # --- Destination ---
        ttk.Label(body, text=_("Destination (parent folder on Proton Drive)"),
                  font=("", 10, "bold")).pack(anchor="w")
        dest_var = tk.StringVar(value=mapping["dest_parent"] if is_edit else "/my-files")
        dest_row = ttk.Frame(body)
        dest_row.pack(fill="x", pady=(2, 10))
        ttk.Entry(dest_row, textvariable=dest_var).pack(side="left", fill="x", expand=True)
        # Sélecteur des destinations EXISTANTES sur Proton (y compris les
        # dossiers partagés en écriture sous /shared-with-me) : évite les
        # fautes de frappe d'une retranscription manuelle — une destination
        # mal tapée créerait une NOUVELLE arborescence au lieu de rejoindre
        # l'existante.
        ttk.Button(dest_row, text=_("🔍 Browse Proton…"),
                   command=lambda: RemoteFolderPicker(dlg, self, dest_var)
                   ).pack(side="left", padx=(6, 0))

        # --- Zone Mode de synchro (envoi seul / deux sens) ---
        # Deux sens : dossiers seulement (le moteur ne prend pas un fichier).
        # Les réglages d'envoi que le moteur ignore en deux sens sont grisés par
        # toggle_delete, comme ceux de la suppression.
        sync_frame = ttk.LabelFrame(body, text=_("Sync mode"), padding=(8, 2))
        sync_frame.pack(fill="x", pady=(0, 4))
        sync_var = tk.StringVar(value=sync_mode(mapping) if is_edit else "upload")
        sync_row = ttk.Frame(sync_frame)
        sync_row.pack(fill="x")
        ttk.Radiobutton(sync_row, variable=sync_var, value="upload",
                        text=_("Upload"),
                        command=lambda: toggle_delete(probe=False)
                        ).pack(side="left", padx=(0, 10))
        twoway_radio = ttk.Radiobutton(
            sync_row, variable=sync_var, value="twoway", text=_("Two-way"),
            command=lambda: toggle_delete())
        twoway_radio.pack(side="left", padx=(0, 10))
        if m_type != "folder":
            twoway_radio.configure(state="disabled")
        ttk.Label(sync_row, wraplength=480, foreground="#444466", justify="left",
                  text=_("Both ways. Folders only; no overlap with another mapping.")
                  ).pack(side="left", fill="x", expand=True)

        # --- Zone Fichiers modifiés (mode de conflit) ---
        conf_frame = ttk.LabelFrame(body, text=_("Modified files"), padding=8)
        conf_frame.pack(fill="x", pady=(0, 8))

        conf_init = (mapping.get("conflict_mode") or "replace") if is_edit else "replace"
        conf_var = tk.StringVar(value=conf_init)

        ttk.Radiobutton(conf_frame, variable=conf_var, value="replace",
                        text=_("Replace — the previous version goes to the Proton trash")
                        ).pack(anchor="w")
        rev_radio = ttk.Radiobutton(
            conf_frame, variable=conf_var, value="revision",
            text=_("Keep a revision — the previous version stays attached to the file"))
        rev_radio.pack(anchor="w")

        conf_note = ttk.Label(conf_frame, text="", wraplength=600,
                              foreground="#7a5c00", justify="left")
        conf_note.pack(anchor="w", pady=(2, 0))

        # CLI trop ancien : on GRISE le choix sans TOUCHER à la valeur
        # enregistrée. Effacer le réglage ferait perdre silencieusement une
        # configuration voulue, alors que la situation est temporaire (mettre
        # le CLI à jour la rétablit). Le mapping fonctionnera en remplacement
        # d'ici là, ce que la note explique.
        if not self._cli_supports_revisions():
            rev_radio.configure(state="disabled")
            # Version INCONNUE et version TROP ANCIENNE mènent au même repli,
            # mais pas au même message : affirmer « trop ancien » quand on n'a
            # pas pu lire la version serait une cause inventée.
            _connue = bool(_HAS_ENGINE and _ENGINE.cli_version())
            if conf_init == "revision":
                conf_note.configure(text=_(
                    "This mapping asks for revisions, but the installed Proton CLI "
                    "is too old to create them: it will run in replace mode until "
                    "the CLI is updated. The setting is kept.") if _connue else _(
                    "This mapping asks for revisions, but the Proton CLI version "
                    "could not be determined, so they cannot be used: it will run "
                    "in replace mode. The setting is kept."))
            else:
                conf_note.configure(text=_(
                    "Revisions need a newer Proton CLI than the one installed."
                    ) if _connue else _(
                    "Revisions are unavailable: the Proton CLI version could not "
                    "be determined."))

        # --- Zone Suppression ---
        del_frame = ttk.LabelFrame(body, text=_("Deletion propagation"), padding=8)
        del_frame.pack(fill="x", pady=(0, 8))

        # État initial depuis le mapping existant
        allow_init = bool(mapping.get("allow_delete")) if is_edit else False
        mode_init = (mapping.get("delete_mode") or "trash") if is_edit else "trash"
        kind_init = (mapping.get("source_kind") or "") if is_edit else ""

        allow_var = tk.BooleanVar(value=allow_init)
        mode_var = tk.StringVar(value=mode_init)
        srckind_var = tk.StringVar(value=kind_init)

        allow_chk = ttk.Checkbutton(
            del_frame,
            text=_("Allow this mapping to delete on Proton what was deleted locally"),
            variable=allow_var, command=lambda: toggle_delete())
        allow_chk.pack(anchor="w")

        # Case opt-in : cochée = conserver sur Proton les noms exclus SUR CE
        # mapping ("excluded_remote": "keep"). Décochée = clé absente = prune
        # (la copie déjà envoyée part à la corbeille). Les exclusions globales
        # nettoient toujours, quelle que soit la case.
        # Libellé court, la limite est dans la note en dessous. Une Checkbutton
        # ne se replie pas d'elle-même : le style lui donne la même largeur que
        # les notes, pour qu'une traduction longue (l'allemand) ne soit pas
        # coupée au bord du cadre. Grisée avec les autres sous-contrôles par
        # toggle_delete : sans suppression, la case ne change rien.
        ttk.Style(dlg).configure("Wrap.TCheckbutton", wraplength=600)
        keep_excluded_var = tk.BooleanVar(
            value=bool(is_edit and mapping.get("excluded_remote") == "keep"))
        keep_excluded_chk = ttk.Checkbutton(
            del_frame, style="Wrap.TCheckbutton",
            text=_("Keep already-uploaded files and folders on Proton once they "
                   "are excluded"),
            variable=keep_excluded_var)
        keep_excluded_chk.pack(anchor="w", pady=(2, 0))
        ttk.Label(del_frame, wraplength=600, foreground="#444466", justify="left",
                  text=_("Only this mapping's exclusions are concerned; a global "
                         "exclusion still removes the copy on Proton.")
                  ).pack(anchor="w", padx=(22, 0))

        # Note affichée quand la destination est sous « Partagé avec moi » : la
        # suppression y est impossible (limitation CLI) -> mapping en ajout seul.
        shared_note = ttk.Label(del_frame, text="", wraplength=600,
                                foreground="#7a5c00", justify="left")

        # Sous-zone activée seulement si allow coché
        sub = ttk.Frame(del_frame)
        sub.pack(fill="x", pady=(2, 0))

        def set_shared_note(text):
            """La note ne prend de place que quand elle a un texte (le dialogue
            doit tenir sur un écran de 1024 × 600)."""
            shared_note.config(text=text)
            if text:
                shared_note.pack(anchor="w", pady=(2, 0), before=sub)
            else:
                shared_note.pack_forget()

        # Où va ce qui est supprimé, selon le mode : une phrase, plus de choix.
        # Le choix « définitif » n'est plus proposé (le CLI Proton ne permet plus
        # de supprimer définitivement de façon fiable : il faut passer par
        # /trash, où seul le NOM désigne l'élément). Le bouton radio qui restait
        # seul, « Corbeille Proton », ne choisissait plus rien ; il est remplacé
        # par cette phrase. La valeur « permanent » d'un ancien mapping n'est
        # pas effacée (décision du 11 déc.) : elle reste dans le fichier, non
        # honorée, et redeviendra effective si le CLI le permet un jour.
        trash_lbl = ttk.Label(sub, text="", wraplength=600, foreground="#444466",
                              justify="left")
        trash_lbl.pack(anchor="w", pady=1)
        if mode_init == "permanent":
            ttk.Label(sub, foreground="#7a5c00", wraplength=600, justify="left",
                      text=_("This mapping is set to permanent deletion, which the "
                             "Proton CLI no longer allows reliably: it deletes to the "
                             "trash instead. The setting is kept.")
                      ).pack(anchor="w", pady=1)

        def show_trash_text():
            # La case dit ce qu'elle autorise dans le mode choisi : en deux sens,
            # elle autorise aussi la suppression ici de ce qui a été supprimé sur
            # Proton.
            allow_chk.config(text=_(
                "Allow this mapping to propagate deletions both ways")
                if sync_var.get() == "twoway" else _(
                "Allow this mapping to delete on Proton what was deleted locally"))
            if sync_var.get() == "twoway":
                trash_lbl.config(text=_(
                    "Deleted here → it goes to the Proton trash. Deleted on "
                    "Proton → it is deleted here; the deleted version stays in "
                    "the Proton trash. Recoverable until you empty it."))
            else:
                trash_lbl.config(text=_(
                    "What is deleted here goes to the Proton trash, recoverable "
                    "until you empty it."))

        # Détection du type de source
        detect_lbl = ttk.Label(sub, text="", wraplength=600, foreground="#444466",
                               justify="left")
        detect_lbl.pack(anchor="w", pady=(2, 0))

        kind_row = ttk.Frame(sub)
        kind_row.pack(anchor="w", pady=1)
        ttk.Label(kind_row, text=_("Confirmed source type: ")).pack(side="left")
        rb_nfs = ttk.Radiobutton(kind_row, text=_("NFS (network/NAS)"),
                                 variable=srckind_var, value="nfs")
        rb_nfs.pack(side="left", padx=(0, 10))
        rb_local = ttk.Radiobutton(kind_row, text=_("Local (internal disk)"),
                                   variable=srckind_var, value="local")
        rb_local.pack(side="left")

        warn_lbl = ttk.Label(sub, text="", wraplength=600, foreground="#b00020",
                             justify="left")
        warn_lbl.pack(anchor="w", pady=(2, 0))

        def detect_and_show():
            """Lance la détection sur la source courante et met à jour l'affichage."""
            path = src_var.get().strip()
            warn_lbl.config(text="")
            if not path:
                detect_lbl.config(text=_("(pick a source to detect its type)"))
                return
            if not _HAS_MOUNT_CHECK:
                detect_lbl.config(
                    text=_("⚠ Detection module missing (mount_check.py) — "
                         "pick the type manually."))
                return
            # Pour un fichier, on analyse son dossier parent.
            probe = path if os.path.isdir(path) else os.path.dirname(path)
            info = mount_check.detect_source_kind(probe)
            detected = info["kind"]
            detect_lbl.config(text="🔎 " + info.get("detail", ""))
            # Pré-sélectionner le type détecté si l'utilisateur n'a pas déjà choisi
            if detected in ("nfs", "local"):
                if not srckind_var.get():
                    srckind_var.set(detected)
                # Avertir si le choix actuel contredit la détection
                if srckind_var.get() != detected:
                    warn_lbl.config(
                        text=_("⚠ You chose “{a}” but the source is detected as "
                               "“{b}”. Check before saving.").format(
                                   a=srckind_var.get(), b=detected))
            elif detected == "missing":
                warn_lbl.config(
                    text=_("⚠ Source currently missing or unreachable — could not "
                           "detect the type. If it is an unmounted NAS share, "
                           "mount it first."))

        def kind_needed():
            """Le type de source est exigé quand la suppression est permise, et
            TOUJOURS en deux sens : le moteur télécharge dans la source, il doit
            pouvoir vérifier son montage avant chaque passage."""
            return allow_var.get() or sync_var.get() == "twoway"

        def toggle_delete(probe=True):
            state = "normal" if allow_var.get() else "disabled"
            kind_state = "normal" if kind_needed() else "disabled"
            # « Garder les exclus sur Proton » vaut pour les deux modes : sans
            # elle, la copie Proton d'un nom exclu sur CE mapping part à la
            # corbeille, en envoi comme en deux sens (twoway._trash_excluded).
            # Grisée seulement quand la suppression n'est pas permise.
            # rb_perm retiré : le choix « définitif » n'est plus proposé.
            for w in (rb_nfs, rb_local):
                w.config(state=kind_state)
            keep_excluded_chk.config(state=state)
            show_trash_text()
            if kind_needed():
                # probe=False : appel venu d'une TRACE de frappe
                # (apply_shared_lock suit dest_var/src_var à chaque caractère).
                # detect_and_show() sonde le montage (mount_check ->
                # os.path.exists) sur le fil principal : la déclencher à chaque
                # frappe recréait le spam désamorcé plus haut, et pouvait GELER
                # l'interface sur un montage NFS effondré. La détection reste
                # déclenchée par les gestes EXPLICITES : case cochée, Parcourir,
                # FocusOut du champ Source, changement manuel du type.
                if probe:
                    detect_and_show()
            else:
                detect_lbl.config(text="")
                warn_lbl.config(text="")

        # Re-détecter si l'utilisateur change manuellement le type
        srckind_var.trace_add("write", lambda *a: detect_and_show() if kind_needed() else None)
        # Re-détecter si la source est tapée à la main
        src_var.trace_add("write", lambda *a: None)  # évite le spam ; détection via Parcourir / focus-out
        src_entry.bind("<FocusOut>", lambda e: detect_and_show() if kind_needed() else None)

        def apply_shared_lock(*_a):
            """Destination sous « Partagé avec moi » : comportement CONDITIONNÉ à
            la version du CLI.
              • CLI < 0.5.0 : la mise à la corbeille y est impossible. On force
                l'AJOUT SEUL (case décochée ET désactivée). Ce n'est pas de la
                prudence : sans ce verrou, les tentatives échouent une à une en
                descendant dans l'arbre et allongent inutilement la synchro.
              • CLI ≥ 0.5.0 : la suppression fonctionne (elle atterrit dans la
                corbeille DU PROPRIÉTAIRE). On rend donc la case disponible, mais
                on avertit en permanence de ce que cela implique — voir aussi la
                confirmation renforcée au passage en mode miroir.
            Ré-évalué en direct quand la destination change."""
            is_shared = dest_var.get().strip().rstrip("/").startswith("/shared-with-me")
            if is_shared and not self._shared_delete_capability():
                allow_var.set(False)
                allow_chk.config(state="disabled")
                set_shared_note(_(
                    "Deletions can't be propagated to a “Shared with me” "
                    "destination with this Proton CLI version: this mapping is "
                    "upload-only."))
            elif is_shared:
                allow_chk.config(state="normal")
                # Aperçu du chemin distant SEULEMENT si la source est un chemin
                # absolu : basename() d'une saisie relative/fantaisiste renverrait
                # la chaîne entière, et l'aperçu afficherait du charabia avec
                # l'autorité d'un vrai chemin. isabs est un test purement textuel
                # (aucune sonde disque), sûr à la frappe. Source non absolue ->
                # message générique existant (branche « if target » ci-dessous).
                src_now = src_var.get().strip()
                target = (mapping_remote_path(dest_var.get(), src_now)
                          if os.path.isabs(src_now) else "")
                # Le chemin est ISOLÉ sur sa propre ligne : noyé dans le
                # paragraphe, il se coupait en fin de ligne et devenait illisible,
                # alors que c'est justement l'information qui borne la portée de
                # l'avertissement.
                if target:
                    set_shared_note(_(
                        "This folder belongs to someone else.\n\n{p}\n\n"
                        "If you enable deletion, anything inside that subfolder "
                        "that is missing locally is deleted and sent to the "
                        "OWNER'S trash. The rest of their shared folder is not "
                        "touched.").format(p=target))
                else:
                    set_shared_note(_(
                        "This folder belongs to someone else.\n\n"
                        "Once you pick a source, deletion will only affect the "
                        "subfolder named after it, inside this shared folder.\n\n"
                        "Anything missing locally is deleted from there and sent "
                        "to the OWNER'S trash. The rest of their shared folder is "
                        "not touched."))
            else:
                allow_chk.config(state="normal")
                set_shared_note("")
            toggle_delete(probe=False)   # (re)synchronise l'état des sous-contrôles, SANS sonde de montage
            fit_height()

        def fit_height():
            """Agrandit le dialogue quand son contenu dépasse la hauteur courante
            (note « Partagé avec moi » sur plusieurs lignes : le Mode et le type
            de source passaient sous les boutons). Plafond : 90 % de l'écran.
            Jamais de réduction : l'utilisateur garde sa taille.

            Fenêtre encore cachée (construction) : on ne fait que NOTER la
            taille, show_dialog() la posera avec la position. Fenêtre déjà
            affichée (la note apparaît quand on change la destination) : on
            agrandit SANS déplacer — la position courante est reprise dans la
            même géométrie, sinon le gestionnaire de fenêtres replace la
            fenêtre."""
            # Fenêtre cachée : update_idletasks calcule les tailles demandées
            # sans rien peindre.
            dlg.update_idletasks()
            need = body.winfo_reqheight() + btns.winfo_reqheight()
            height = min(need, int(dlg.winfo_screenheight() * 0.90))
            if height <= dlg_size[1]:
                return
            dlg_size[1] = height
            if not dlg.winfo_ismapped():
                return
            m = re.match(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)", dlg.geometry())
            if not m:
                return
            # Tk peut écrire « +-5 » pour une coordonnée négative.
            def _coord(txt):
                return int(txt.replace("+-", "-").lstrip("+"))
            width = int(m.group(1))
            x = _coord(m.group(3))
            y = max(0, min(_coord(m.group(4)), dlg.winfo_screenheight() - height))
            dlg.geometry(f"{width}x{height}+{x}+{y}")

        dest_var.trace_add("write", apply_shared_lock)
        # La note nomme désormais le sous-dossier réel (destination + nom de la
        # source) : elle doit donc suivre les DEUX champs, pas seulement la
        # destination.
        src_var.trace_add("write", apply_shared_lock)
        apply_shared_lock()  # état initial (verrou + sous-contrôles)

        # --- Validation et OK ---
        # checked : la destination a déjà été lue et le choix fait (voir
        # « Contenu déjà sur Proton » plus bas) ; on_ok est alors rappelé.
        def on_ok(checked=False):
            source = src_var.get().strip()
            dest = dest_var.get().strip()
            if not source:
                dlg_warning(dlg, _("Enter a source."), title=_("Missing source"))
                return
            # Une source non ABSOLUE n'est jamais légitime : le moteur compare des
            # chemins normalisés absolus, les watchers posent leurs watches dessus,
            # et l'aperçu/avertissements en dérivent le chemin distant. Accepter
            # « jjk... » créait un mapping fantaisiste (constaté en prod). On ne
            # teste PAS l'existence : une source NAS non montée au moment de
            # l'édition reste un cas légitime (le moteur la saute proprement).
            if not os.path.isabs(source):
                dlg_warning(
                    dlg,
                    _("The source must be an ABSOLUTE path (starting with “/”).\n"
                      "Use “Browse…” or fix the path you typed."),
                    title=_("Invalid source"))
                return
            if not dest:
                dlg_warning(dlg, _("Enter a destination."), title=_("Missing destination"))
                return
            # La destination doit vivre sous une racine INSCRIPTIBLE de Proton
            # Drive : « /my-files » ou « /shared-with-me ». Les autres racines de
            # premier niveau (Photos, Devices) sont des espaces spéciaux non
            # visés par ce projet, et toute autre saisie (chemin relatif,
            # charabia) produirait un mapping fantaisiste — même famille que la
            # validation de source ci-dessus. Comparaison à FRONTIÈRE de segment
            # (« /my-filesX » ne passe pas). Test purement textuel, la validité
            # réelle du dossier reste tranchée par « Parcourir Proton… » et par
            # le moteur.
            _d = dest.rstrip("/") or "/"
            if not any(_d == r or _d.startswith(r + "/")
                       for r in ("/my-files", "/shared-with-me")):
                dlg_warning(
                    dlg,
                    _("The destination must be a Proton Drive folder under\n"
                      "“/my-files” or “/shared-with-me”.\n"
                      "Use “Browse Proton…” to pick it."),
                    title=_("Invalid destination"))
                return
            if sync_var.get() == "twoway" and m_type != "folder":
                dlg_warning(dlg, _("⚠ Two-way needs a folder: a single file can only be uploaded."),
                            title=_("Sync mode"))
                return
            new_m = {"type": m_type, "source": source, "dest_parent": dest}
            two_way = sync_var.get() == "twoway"
            # Dossier d'arrivée sur Proton (destination + nom de la source) déjà
            # occupé par un autre mapping, ou imbriqué avec le sien : refusé.
            # Les deux se mettraient à la corbeille l'un l'autre quand les
            # suppressions sont propagées. Le mapping édité ne compte pas.
            # En édition, un conflit qui existait DÉJÀ avec ce mapping ne bloque
            # pas : on peut encore changer ses autres réglages (le conflit est
            # signalé au chargement). Seul un conflit NOUVEAU est refusé.
            # Ces contrôles sont ceux des mappings d'envoi : entre envois seulement.
            # Un mapping deux sens est contrôlé par _warn_twoway_conflicts (il
            # reste dans le fichier, le moteur ne le lance pas tant que ce n'est
            # pas corrigé).
            others = [o for o in self.mappings
                      if o is not mapping and sync_mode(o) == "upload"]
            if two_way:
                others = []
            if is_edit:
                already = {id(o) for o in others
                           if first_arrival_conflict(mapping, [o]) is not None}
                others = [o for o in others if id(o) not in already]
            clash = first_arrival_conflict(new_m, others)
            if clash is not None:
                other, kind, mine, theirs = clash
                o_src = other.get("source", "?")
                if kind == "same":
                    msg = _("This mapping would put its content in {r} on Proton, "
                            "where the mapping of {o} already puts its own.\n\n"
                            "Their files would mix there, and each mapping would "
                            "send the other's files to the trash when deletions "
                            "are propagated.").format(r=mine, o=o_src)
                elif kind == "inside":
                    msg = _("This mapping would put its content in {r} on Proton, "
                            "inside {t}, where the mapping of {o} puts its own.\n\n"
                            "That mapping would send this content to the trash "
                            "when its deletions are propagated.").format(
                                r=mine, t=theirs, o=o_src)
                else:
                    msg = _("This mapping would put its content in {r} on Proton, "
                            "and the mapping of {o} already puts its own inside "
                            "it, in {t}.\n\n"
                            "This mapping would send that content to the trash "
                            "when its deletions are propagated.").format(
                                r=mine, t=theirs, o=o_src)
                dlg_warning(dlg, msg + "\n\n" + _("Choose another destination."),
                            title=_("Proton folder already used"))
                return
            # Même contrôle contre l'AUTRE fichier en service (planification ou
            # temps réel). Un conflit qui existait déjà pour ce mapping ne
            # bloque pas sa modification ; seul un conflit nouveau est refusé.
            cand = dict(new_m)
            if is_edit and mapping.get("exclusions"):
                cand["exclusions"] = mapping["exclusions"]
            try:
                running = running_mappings_files()
                # Seulement pour un fichier en service : un fichier en
                # préparation se contrôle à son installation (confirmation),
                # et un passage manuel dessus retient quand même les
                # suppressions dans le moteur.
                found = (cross_file_conflicts(self.config_path, [cand],
                                              self.global_exclusions, running)
                         if file_in_service(self.config_path, running)
                         and not two_way else [])
                if is_edit and found:
                    def _key(c):
                        return (c[1], c[2].get("source"), c[2].get("dest_parent"))
                    already = {_key(c) for c in cross_file_conflicts(
                        self.config_path, [mapping], self.global_exclusions, running)}
                    found = [c for c in found if _key(c) not in already]
            except Exception:
                found = []
            if found:
                _i, other_file, theirs, kind, mine, theirs_folder = found[0]
                dlg_warning(dlg, _(
                    "This mapping would put its content in {r} on Proton. In {f}, "
                    "a mappings file in service, the mapping of {o} puts its own "
                    "in {t}: the same folder, or one nested with it.\n\nThe two "
                    "passes would send each other's files to the trash when "
                    "deletions are propagated.").format(
                        r=mine, f=os.path.basename(other_file),
                        o=theirs.get("source", "?"), t=theirs_folder)
                    + "\n\n" + _("Choose another destination."),
                    title=_("Proton folder already used"))
                return
            # Conserver les exclusions existantes si on édite
            if is_edit and mapping.get("exclusions"):
                new_m["exclusions"] = mapping["exclusions"]
            # Mode de conflit : on n'écrit la clé QUE si elle diffère du défaut,
            # pour ne pas alourdir les fichiers de mappings existants d'un
            # réglage qui ne change rien. La valeur est enregistrée même quand
            # le bouton est grisé (CLI trop ancien) : le réglage voulu survit à
            # la mise à jour du CLI.
            if conf_var.get() == "revision":
                new_m["conflict_mode"] = "revision"
            # Type de source d'un mapping deux sens : exigé et écrit même sans
            # suppression (voir kind_needed).
            if two_way and not allow_var.get():
                chosen_kind = srckind_var.get()
                if chosen_kind not in ("nfs", "local"):
                    dlg_warning(
                        dlg,
                        _("A two-way mapping downloads into its source, so its "
                          "mount is checked before every pass: confirm the "
                          "source type (NFS or local) before saving."),
                        title=_("Source type required"))
                    return
                new_m["source_kind"] = chosen_kind
            # Contenu DÉJÀ présent dans le dossier Proton d'un mapping d'envoi
            # avec suppressions : son premier passage mettrait à la corbeille
            # ce qui y manque en local. Lu une fois (premier niveau), dans un
            # fil ; on_ok est rappelé avec checked=True selon le choix. Pas
            # pour un mapping deux sens (il récupère ce qui n'est que sur
            # Proton) ni pour un mapping existant dont ni les suppressions, ni
            # la source, ni la destination ne changent.
            if (not checked and m_type == "folder" and not two_way
                    and allow_var.get()
                    and (not is_edit or not mapping.get("allow_delete")
                         or (mapping.get("source") or "").strip() != source
                         or (mapping.get("dest_parent") or "").strip() != dest)):
                self._check_new_mirror(dlg, ok_button, source, dest, mapping,
                                       keep_excluded_var.get(), allow_var,
                                       on_ok)
                return
            # Réglages de suppression
            if allow_var.get():
                chosen_kind = srckind_var.get()
                if chosen_kind not in ("nfs", "local"):
                    dlg_warning(
                        dlg,
                        _("You enabled deletion: confirm the source type "
                          "(NFS or local) before saving."),
                        title=_("Source type required"))
                    return
                # Plus de confirmation « définitif » : ce mode n'est plus
                # proposé ni honoré ; un ancien mapping garde seulement sa valeur.
                # AVERTISSEMENT FORT : miroir vers un dossier appartenant à AUTRUI.
                # Depuis le CLI 0.5.0 la suppression y fonctionne — et atterrit dans
                # la corbeille DU PROPRIÉTAIRE. Sur un espace collaboratif, un
                # miroir efface donc le travail des autres (tout ce qui n'est pas
                # dans la source locale). La limitation levée était accidentellement
                # protectrice : cet avertissement la remplace.
                if dest.rstrip("/").startswith("/shared-with-me"):
                    if not dlg_confirm(
                        dlg,
                        _("This destination is a folder shared with you — it "
                          "belongs to someone else.\n\n"
                          "With deletion enabled, every file inside\n{p}\n"
                          "and its subfolders that is missing from your local "
                          "source will be deleted and sent to the OWNER'S trash — "
                          "including files other people put there. Only that "
                          "subfolder is affected: neither the rest of the shared "
                          "folder nor the rest of the Drive.\n\n"
                          "Only enable deletion on a folder you are the sole "
                          "contributor to, as one-way delivery to its owner. Any "
                          "other use is potentially destructive.\n\n"
                          "Enable deletion on this shared folder?"
                          ).format(p=mapping_remote_path(dest, source) or dest),
                        title=_("Deletion on a shared folder"), kind="warning",
                        ok_text=_("Enable"), cancel_text=_("Cancel")):
                        return
                new_m["allow_delete"] = True
                new_m["delete_mode"] = mode_var.get()
                new_m["source_kind"] = chosen_kind

            # AVERTISSEMENT FORT (chantier v1.5.0) : si ce mapping est NFS et que
            # sa source dépend d'une correspondance de chemin déclarée, vérifier le
            # verdict du dernier self-test de CETTE paire. Rouge / jamais testée /
            # invalidée -> on avertit et on demande confirmation. Vert -> on laisse
            # passer sans bruit. On NE bloque PAS en dur (pas d'impasse) ; on
            # renvoie l'utilisateur vers Configuration où les points colorés vivent.
            if _HAS_CONFIG and new_m.get("source_kind") == "nfs":
                try:
                    pair = appconfig.pair_covering(new_m["source"])
                except Exception:
                    pair = None
                if pair:
                    try:
                        verdict = appconfig.selftest_verdict(pair["local"], pair["nas"])
                    except Exception:
                        verdict = None
                    if verdict != "green":
                        if verdict == "red":
                            detail = _("its last test FAILED (paths do not match)")
                        elif verdict == "yellow":
                            detail = _("its last test reported a problem")
                        else:
                            detail = _("it has not been tested yet")
                        if not dlg_confirm(
                            dlg,
                            _("This folder is on the NAS and depends on the path "
                              "correspondence {l} ↔ {n}, but {d}.\n\n"
                              "If the correspondence is wrong, real-time sync may not "
                              "work for this folder. You can check it in "
                              "Configuration (coloured dots next to each "
                              "correspondence).\n\nAdd this mapping anyway?").format(
                                  l=pair["local"], n=pair["nas"], d=detail),
                            title=_("Correspondence not validated"), kind="warning",
                            ok_text=_("Add anyway"), cancel_text=_("Cancel")):
                            return

            # Clés que ce dialogue n'édite pas : reportées telles quelles.
            # excluded_remote EST édité par la case ci-dessus : on l'écrit
            # APRÈS la copie, sinon une case décochée restaurerait l'ancienne clé.
            set_sync_mode(new_m, sync_var.get())
            if is_edit:
                carry_unknown_keys(mapping, new_m)
            if keep_excluded_var.get():
                new_m["excluded_remote"] = "keep"
            else:
                new_m.pop("excluded_remote", None)
            result["value"] = new_m
            dlg.destroy()

        ttk.Button(btns, text=_("Cancel"), command=dlg.destroy).pack(side="right", padx=2)
        ok_button = ttk.Button(btns, text="OK", command=on_ok)
        ok_button.pack(side="right", padx=2)
        fit_height()   # les boutons comptent dans la hauteur demandée

        def show_dialog():
            """Affichage UNIQUE : taille et position posées ensemble, puis un
            seul deiconify(), puis le grab (une fenêtre cachée ne peut pas le
            recevoir). Position : centrée horizontalement sur la fenêtre
            principale, au tiers vertical, bornée aux deux bouts pour rester
            entièrement visible."""
            sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
            w = min(max(dlg_size[0], body.winfo_reqwidth()), int(sw * 0.95))
            h = min(dlg_size[1], int(sh * 0.90))
            dlg_size[0], dlg_size[1] = w, h
            x = self.winfo_rootx() + (self.winfo_width() - w) // 2
            y = self.winfo_rooty() + (self.winfo_height() - h) // 3
            x = max(0, min(x, sw - w))
            y = max(0, min(y, sh - h))
            dlg.geometry(f"{w}x{h}+{x}+{y}")
            dlg.deiconify()
            _safe_grab(dlg)

        show_dialog()
        self.wait_window(dlg)
        return result["value"]

    def _check_new_mirror(self, dlg, ok_button, source, dest, mapping,
                          keep_excluded, allow_var, on_ok):
        """Avant d'enregistrer un mapping d'envoi avec suppressions : lit le
        dossier Proton qu'il remplira (un appel du CLI, dans un fil) et, s'il
        contient déjà quelque chose qui partirait à la corbeille, le dit.
        Trois choix : activer quand même, enregistrer sans les suppressions,
        revenir. Une lecture qui échoue ne bloque pas : on le dit, et on
        propose d'enregistrer quand même."""
        global_ex = None
        mapping_ex = None
        if _ENGINE is not None:
            g = self.global_exclusions or {}
            global_ex = _ENGINE.Exclusions(g.get("names"), g.get("patterns"))
            own = (mapping or {}).get("exclusions") or {}
            mapping_ex = _ENGINE.Exclusions(own.get("names"), own.get("patterns"))
        exclusions = (global_ex.merged_with(mapping_ex)
                      if global_ex is not None else None)
        keep = mapping_ex if keep_excluded else None
        ok_button.config(state="disabled")
        self.status.set(_("Checking the destination on Proton…"))

        def work():
            try:
                res = check_destination_content(dest, source, exclusions, keep)
            except Exception as exc:
                res = {"state": "failed", "remote": None, "error": str(exc)}
            self._ui(lambda: done(res))

        def done(res):
            self.status.set("")
            try:
                if not dlg.winfo_exists():
                    return
                ok_button.config(state="normal")
            except tk.TclError:
                return
            state = res.get("state")
            leaving = res.get("leaving") or []
            common = res.get("common") or []
            if state == "absent" or (state == "ok" and not leaving
                                     and not common):
                on_ok(checked=True)
                return
            remote = res.get("remote") or dest
            if state == "failed":
                go = dlg_confirm(dlg, _(
                    "The Proton folder {p} could not be read, so whatever it "
                    "may already hold could not be checked.\n\n"
                    "If it already holds files that are not in your local "
                    "folder, the first pass with deletion sends them to the "
                    "trash on Proton.\n\n{e}").format(
                        p=remote, e=res.get("error") or "").rstrip()
                    + "\n\n" + _("Save anyway?"),
                    title=_("Content already on Proton"), kind="warning",
                    ok_text=_("Save anyway"), cancel_text=_("Back"))
                if go:
                    on_ok(checked=True)
                else:
                    _safe_grab(dlg)
                return
            parts = [_("The Proton folder {p} already holds content.").format(
                p=remote)]
            if leaving:
                parts.append(
                    _("{n} item(s) there are not in your local folder:").format(
                        n=len(leaving))
                    + "\n" + _name_lines(leaving) + "\n"
                    + _("With deletion enabled, the first pass sends them to "
                        "the trash on Proton (the trash of the folder's owner), "
                        "where they can be recovered until it is emptied."))
            if common:
                parts.append(
                    _("{n} subfolder(s) exist on both sides:").format(
                        n=len(common))
                    + "\n" + _name_lines(common) + "\n"
                    + _("Their content was not checked: what they hold on "
                        "Proton and is missing here goes to the trash as "
                        "well."))
            parts.append(_(
                "Your local files are not touched, nor the rest of the Drive. "
                "To see everything that would go, run a pass with “Test "
                "(dry-run)” and “Propagate deletions” checked."))
            choice = dlg_choice(
                dlg, "\n\n".join(parts), title=_("Content already on Proton"),
                kind="warning", ok_text=_("Enable anyway"),
                alt_text=_("Save without deletion"), cancel_text=_("Back"))
            if choice == "ok":
                on_ok(checked=True)
            elif choice == "alt":
                allow_var.set(False)
                on_ok(checked=True)
            else:
                _safe_grab(dlg)

        threading.Thread(target=work, daemon=True).start()

    def on_add_folder(self):
        m = self._mapping_dialog("folder")
        if m is None:
            return
        self.mappings.append(m)
        self._set_dirty(True)
        self._refresh_tree()
        self.status.set(_("Added (folder): {s}").format(s=m["source"]))

    def on_add_file(self):
        m = self._mapping_dialog("file")
        if m is None:
            return
        self.mappings.append(m)
        self._set_dirty(True)
        self._refresh_tree()
        self.status.set(_("Added (file): {s}").format(s=m["source"]))

    def _selected_index(self):
        """Index de l'UNIQUE mapping sélectionné, pour les opérations ciblées
        (Modifier / Exclusions du mapping / Supprimer). Le tableau autorise la
        multi-sélection (pour l'amorçage), mais ces opérations n'ont de sens que sur
        un seul mapping : si 0 ou plusieurs lignes sont sélectionnées, on avertit
        plutôt que d'agir en douce sur la première."""
        sel = self.tree.selection()
        if not sel:
            dlg_info(self, _("First select a row in the list."), title=_("No selection"))
            return None
        if len(sel) > 1:
            dlg_info(self, _("Several mappings are selected. This action applies to "
                     "a single mapping — select just one row."),
                     title=_("Single selection required"))
            return None
        return int(sel[0])

    def on_edit_mapping(self):
        """Ouvre le dialogue complet d'édition du mapping sélectionné, puis gère
        les changements de VOCATION (additif <-> miroir) sur un mapping déjà
        amorcé (Bloc 2) :
          - additif amorcé -> miroir : le cache ne peut pas rester « prêt » (il
            n'a jamais réconcilié les suppressions). On PRÉVIENT et, sur
            confirmation, on INVALIDE l'amorçage du mapping (il repasse ⏳).
            L'utilisateur ré-amorcera quand il voudra (il peut finir ses autres
            éditions d'abord).
          - miroir amorcé -> additif : aucun amorçage requis (on arrête juste de
            supprimer). Simple information, le cache reste valide.
        Un mapping jamais amorcé ne déclenche aucun avertissement (Q4)."""
        idx = self._selected_index()
        if idx is None:
            return
        old = self.mappings[idx]
        old_mirror = bool(old.get("allow_delete"))
        # Le mapping est-il DÉJÀ amorcé (prêt pour le temps réel) ?
        was_primed = (old.get("type") == "folder"
                      and self._mapping_state_symbol(old) in ("✅", "✅✅"))

        updated = self._mapping_dialog(old["type"], mapping=old)
        if updated is None:
            return
        # Re-résoudre la POSITION du mapping par identité d'objet : pendant que le
        # dialogue tournait (wait_window), une boîte imbriquée a pu consommer le
        # grab et rendre la fenêtre principale cliquable — l'utilisateur a pu y
        # supprimer/déplacer une ligne, périmant `idx`. Écrire self.mappings[idx]
        # sur un index périmé écraserait le mauvais mapping (ou lèverait
        # IndexError). Si l'objet `old` n'est plus dans la liste (supprimé/déplacé),
        # on abandonne l'édition sans rien toucher : la liste reflète déjà le geste
        # de l'utilisateur.
        try:
            idx = next(i for i, _m in enumerate(self.mappings) if _m is old)
        except StopIteration:
            return
        new_mirror = bool(updated.get("allow_delete"))

        # --- Changement de vocation sur un mapping DÉJÀ amorcé ---
        if was_primed and (new_mirror != old_mirror):
            if new_mirror:
                # M15 : cette bascule invalide le cache d'amorçage sur disque —
                # refuser si un passage tourne (il réécrirait le cache et
                # ressusciterait l'amorçage). Contrôle AVANT la confirmation.
                if self._pass_running_warn():
                    return
                # additif -> miroir : l'amorçage doit être refait.
                if not dlg_confirm(
                    self,
                    _("This mapping was primed as ADDITIVE and you are switching it "
                      "to MIRROR (deletion enabled).\n\n"
                      "Its priming can no longer be used as-is: a mirror mapping "
                      "must reconcile the destination before real-time can handle "
                      "its deletions. Saving will therefore RESET this mapping's "
                      "primed state — it becomes unavailable for real-time until you "
                      "prime it again (in mirror mode).\n\n"
                      "Tip: it is best to decide a mapping's vocation before it holds "
                      "a lot of data, so this re-priming stays quick.\n\n"
                      "Save and reset the primed state?"),
                    title=_("Change to mirror mode"), kind="warning",
                    ok_text=_("Save and reset"), cancel_text=_("Cancel")):
                    return
                self.mappings[idx] = updated
                self._invalidate_mapping_cache(updated)
                self._set_dirty(True)
                self._refresh_tree()
                self.status.set(_("Mapping switched to mirror — prime it again to "
                                  "enable real-time deletions: {s}").format(s=updated["source"]))
                return
            else:
                # miroir -> additif : aucun ré-amorçage requis.
                dlg_info(
                    self,
                    _("This mapping switches from MIRROR to ADDITIVE: it will no "
                      "longer delete anything on Proton. No re-priming is required — "
                      "its primed state stays valid.\n\n"
                      "Note: if you switch it back to mirror later, the next mirror "
                      "priming will take longer to reconcile the destination again."),
                    title=_("Change to additive mode"))

        self.mappings[idx] = updated
        self._set_dirty(True)
        self._refresh_tree()
        self.status.set(_("Mapping updated: {s}").format(s=updated["source"]))

    def _invalidate_mapping_cache(self, mapping):
        """Retire du cache l'état « amorcé » (subtree_complete) de la racine du
        mapping et de tous ses sous-dossiers, de sorte que le mapping repasse ⏳
        (non prêt pour le temps réel) et devra être ré-amorcé. N'efface pas le
        reste du cache (les autres mappings). Écriture atomique."""
        if not self.config_path or mapping.get("type") != "folder":
            return
        try:
            if local_cache.forget_subtree(self.config_path,
                                          mapping.get("source", ""),
                                          self._cache_dir()):
                self._cache_memo = None   # forcer la relecture
        except Exception:
            pass

    # ── Transfert d'un mapping vers un AUTRE fichier de mappings ────────────
    def _read_cache_for(self, config_path):
        """Le cache d'un fichier de mappings quelconque (dict, base ou fichier),
        ou None s'il n'en a pas — jamais amorcé, distinct d'un cache vide."""
        try:
            return local_cache.read_all(config_path, self._cache_dir())
        except Exception:
            return None

    @staticmethod
    def _cache_account(cache_data):
        """Compte Proton estampillé dans un cache (clé __meta__.account), ou None."""
        if not isinstance(cache_data, dict):
            return None
        m = cache_data.get("__meta__")
        return m.get("account") if isinstance(m, dict) else None

    def _file_has_mappings(self, config_path):
        """True si le fichier de mappings destination contient déjà ≥1 mapping.
        Lit le JSON sans altérer l'état de l'éditeur. Gère les deux formats
        (liste simple, ou objet {exclusions, mappings})."""
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return False
        if isinstance(raw, list):
            return len(raw) > 0
        if isinstance(raw, dict):
            return len(raw.get("mappings", [])) > 0
        return False

    def on_move_mapping(self):
        """Déplace le mapping sélectionné vers un AUTRE fichier de mappings, avec
        son sous-arbre de cache (pour préserver l'amorçage). Vérification d'identité
        Proton STRICTE : on refuse dès qu'on ne peut pas garantir que la destination
        vise le même compte que la source (cf. cas ci-dessous). Un mapping à la fois."""
        idx = self._selected_index()
        if idx is None:
            return
        if not self.config_path:
            dlg_info(self, _("Save the current mappings file first."),
                     title=_("Move mapping"))
            return
        # M15 : le déplacement mute le cache sur disque (il déplace le sous-arbre
        # d'amorçage) — refuser si un passage tourne, sinon le moteur en cours
        # réécrirait le cache et le déplacement serait perdu en silence.
        if self._pass_running_warn():
            return
        # Le transfert est ATOMIQUE : il enregistrera le fichier source (sans le
        # mapping) juste après avoir écrit la destination et déplacé le cache. Si
        # le fichier source a d'AUTRES modifications non enregistrées, elles seront
        # donc écrites aussi — on prévient et on demande confirmation.
        if self.dirty:
            if not dlg_confirm(self, _("This file has unsaved changes. Moving a "
                "mapping saves the whole file (to keep both files consistent). "
                "Continue and save?"), title=_("Move mapping"), kind="question",
                ok_text=_("Continue"), cancel_text=_("Cancel")):
                return
        mapping = self.mappings[idx]
        two_way = sync_mode(mapping) == "twoway"

        # Choisir le fichier destination (existant ou nouveau) — SANS message
        # d'écrasement (on ajoute au fichier, on ne le remplace pas).
        dest = pick_move_target(self, title=_("Move to which mappings file?"),
                                initialdir=APP_DIR)
        if not dest:
            return
        if os.path.normpath(dest) == os.path.normpath(self.config_path):
            dlg_info(self, _("Source and destination are the same file."),
                     title=_("Move mapping"))
            return

        # ── Vérification d'identité Proton (stricte) ───────────────────────
        src_cache = self._read_cache_for(self.config_path)
        dst_cache = self._read_cache_for(dest)
        src_account = self._cache_account(src_cache)
        dst_account = self._cache_account(dst_cache)
        dest_exists = os.path.exists(dest)

        if dst_cache is not None and dst_account:
            # B a un cache estampillé : must match A.
            if src_account and dst_account != src_account:
                dlg_error(self, _("The destination file is linked to another Proton "
                    "account:\n  destination: {b}\n  source: {a}\n\nTransfer refused "
                    "— the cache must not mix two accounts.").format(
                    a=src_account, b=dst_account), title=_("Different Proton account"))
                return
        elif dest_exists and self._file_has_mappings(dest) and dst_cache is None:
            # B a des mappings mais aucun cache -> identité indéterminable.
            dlg_error(self, _("The destination file already has mappings but no cache "
                "yet, so its Proton account cannot be verified.\n\nPrime the "
                "destination file at least once first, then move the mapping — this "
                "avoids mixing two accounts by mistake."),
                title=_("Destination identity unknown"))
            return
        # Autres cas (B vide/neuf, ou B au même compte, ou A sans cache) : autorisé.

        # Dossier d'arrivée sur Proton déjà occupé (ou imbriqué) par un mapping
        # du fichier de destination : refusé, comme à l'ajout.
        dst_maps = []
        if dest_exists:
            try:
                with open(dest, "r", encoding="utf-8") as f:
                    _raw = json.load(f)
                dst_maps = _raw if isinstance(_raw, list) else (
                    _raw.get("mappings", []) if isinstance(_raw, dict) else [])
            except (OSError, ValueError):
                dst_maps = []
        if two_way:
            # Deux sens : les six relations de sync_mapping_conflicts contre
            # TOUT le fichier destination, puis contre les autres fichiers en
            # service ; le mapping y est écrit sous "sync_mappings".
            lines = twoway_move_conflicts(mapping, dest, leaving=self.config_path)
            if lines:
                dlg_warning(self, "\n\n".join(lines) + "\n\n" + _(
                    "Nothing was moved. Change the folder of one of them first."),
                    title=_("Two-way mappings in conflict"))
                self.status.set(_("Move cancelled."))
                return
            clash = None
        else:
            clash = first_arrival_conflict(mapping, dst_maps)
        if clash is not None:
            other, _kind, mine, theirs = clash
            dlg_warning(self, _(
                "In “{f}”, the mapping of {o} puts its content in {t} on Proton, "
                "which is the same folder as this mapping's ({r}), or nested with "
                "it.\n\nThe two mappings would send each other's files to the "
                "trash when deletions are propagated. Change the destination of "
                "one of them first.").format(
                    f=os.path.basename(dest), o=other.get("source", "?"),
                    t=theirs, r=mine),
                title=_("Proton folder already used"))
            self.status.set(_("Move cancelled."))
            return
        # Si la destination est en service : contre les AUTRES fichiers en
        # service, avec lesquels le mapping tournera une fois déplacé. Le mapping lui-même, encore
        # dans ce fichier-ci, est identique à lui-même et ne compte pas.
        try:
            running = running_mappings_files()
            found = (cross_file_conflicts(dest, [mapping], self.global_exclusions,
                                          running)
                     if file_in_service(dest, running) and not two_way else [])
        except Exception:
            found = []
        if found:
            _i, other_file, theirs, _kind, mine, theirs_folder = found[0]
            dlg_warning(self, _(
                "Once moved, this mapping would put its content in {r} on Proton. "
                "In {f}, a mappings file in service, the mapping of {o} puts its "
                "own in {t}: the same folder, or one nested with it.\n\nThe two "
                "passes would send each other's files to the trash when deletions "
                "are propagated. Change the destination of one of them first."
                ).format(r=mine, f=os.path.basename(other_file),
                         o=theirs.get("source", "?"), t=theirs_folder),
                title=_("Proton folder already used"))
            self.status.set(_("Move cancelled."))
            return

        # ── Exclusions globales : elles font partie de l'empreinte qui rend un
        #    mapping « prêt ». Un mapping amorcé dans A ne reste ✅ dans B que si
        #    B applique les MÊMES exclusions globales. Logique :
        #      - src_excl == dst_excl (identiques, y compris toutes deux vides) :
        #        AUCUN conflit -> on ajoute simplement le mapping, pas de dialogue.
        #      - exclusions différentes, B vide/neuf : les exclusions de A suivent
        #        (message informatif), rien à écraser.
        #      - exclusions différentes, B a des mappings : on regarde si écraser
        #        invaliderait RÉELLEMENT des mappings prêts de B (empreinte testée
        #        un à un). Si OUI -> avertir + choix Annuler/Écraser. Si NON (aucun
        #        mapping prêt réellement impacté) -> écrasement silencieux inoffensif.
        #    `copy_excl` = True -> on écrira les exclusions de A dans B.
        src_excl = {"names": sorted(self.global_exclusions.get("names", []) or []),
                    "patterns": sorted(self.global_exclusions.get("patterns", []) or [])}
        dst_excl = self._read_global_exclusions(dest) if dest_exists else \
                   {"names": [], "patterns": []}
        dst_excl_norm = {"names": sorted(dst_excl.get("names", []) or []),
                         "patterns": sorted(dst_excl.get("patterns", []) or [])}
        dst_has_excl = bool(dst_excl_norm["names"] or dst_excl_norm["patterns"])
        dst_has_maps = dest_exists and self._file_has_mappings(dest)
        same_excl = (src_excl == dst_excl_norm)
        copy_excl = False

        if not same_excl:
            if not dst_has_excl and not dst_has_maps:
                # B neuf/vide : les exclusions de A suivent sans rien écraser.
                copy_excl = True
                if src_excl["names"] or src_excl["patterns"]:
                    dlg_info(self, _("The source file's global exclusions will be "
                        "copied to the destination — this is required so the mapping "
                        "keeps its primed state and syncs the same way."),
                        title=_("Global exclusions copied"))
            else:
                # B a des exclusions et/ou des mappings ET elles diffèrent. On ne
                # dérange l'utilisateur QUE si l'écrasement casserait réellement des
                # mappings prêts de B (test d'empreinte un à un). Un mapping déjà
                # doté des bons filtres (p. ex. après un aller-retour de transfert)
                # n'est PAS compté et ne déclenche pas d'alerte.
                impacted = self._mappings_invalidated_by_globals(
                    dest, src_excl, exclude_source=mapping.get("source", ""))
                if impacted:
                    names = "\n  • ".join(os.path.basename(s.rstrip("/"))
                                          for s in impacted)
                    choice = dlg_confirm(self, _("The destination file uses different "
                        "global exclusions, and applying this file's would make {n} "
                        "already-primed mapping(s) there no longer ready:\n  • {names}\n\n"
                        "They would fall back to ⏳ and need re-priming. Other mappings "
                        "are unaffected.\n\nApply this file's global exclusions to the "
                        "destination?\n(Cancel to check and harmonize them yourself "
                        "first.)").format(n=len(impacted), names=names),
                        title=_("Global exclusions differ"), kind="warning",
                        ok_text=_("Apply and move"), cancel_text=_("Cancel"))
                    if not choice:
                        self.status.set(_("Move cancelled."))
                        return
                # Impacté ou non, on aligne les exclusions de B sur A pour que le
                # mapping transféré reste cohérent (inoffensif si rien n'est prêt).
                copy_excl = True

        # Confirmation.
        if two_way:
            confirm_text = _("Move this two-way mapping to “{f}”?\n\n  • {s}\n\nIt "
                "stays two-way there. Its sync state is kept per mappings file, so "
                "its first pass in the new file starts from a full check of "
                "Proton.\n\nAfterwards, reinstall/restart the background services "
                "of BOTH files (⚡ Real-time…, ⏰ Schedule…) so they follow the "
                "change.")
        else:
            confirm_text = _("Move this mapping to “{f}”?\n\n  • {s}\n\nIts cache "
                "(priming) is moved too, so it stays ready — no re-priming needed as long "
                "as the Proton destination is unchanged.\n\nAfterwards, reinstall/restart "
                "the background services of BOTH files (⚡ Real-time…, ⏰ Schedule…) so "
                "they follow the change.")
        if not dlg_confirm(self, confirm_text.format(
            f=os.path.basename(dest), s=mapping.get("source", "")),
            title=_("Move mapping"), kind="question",
            ok_text=_("Move"), cancel_text=_("Cancel")):
            return

        try:
            self._do_move_mapping(idx, dest, src_account,
                                  copy_excl=copy_excl, src_excl=src_excl)
        except Exception as e:
            dlg_error(self, _("Move failed: {e}").format(e=e), title=_("Move mapping"))
            return

        self.mappings.pop(idx)
        # Transfert ATOMIQUE : la destination et le cache sont déjà écrits ;
        # on persiste MAINTENANT le fichier source (sans le mapping) pour qu'il
        # n'y ait aucun état incohérent, même si l'utilisateur n'enregistre pas
        # ensuite (le mapping ne doit pas « réapparaître » à la réouverture).
        self._save(self.config_path)
        self._refresh_tree()
        self.status.set(_("Mapping moved to {f}: {s}").format(
            f=os.path.basename(dest), s=mapping.get("source", "")))
        dlg_info(self, _("Mapping moved.\n\nRemember to reinstall/restart the "
            "background services of both files (⚡ Real-time…, ⏰ Schedule…) so they "
            "follow the change."), title=_("Move mapping"))

    def _mapping_fp_with_globals(self, mapping, global_excl):
        """Empreinte d'exclusions effective d'un mapping calculée avec des
        exclusions GLOBALES données (pas forcément celles de l'éditeur courant).
        Sert à prédire si un mapping resterait « prêt » sous d'autres exclusions
        globales. None si aucune exclusion effective ou si le moteur d'exclusions
        n'est pas disponible."""
        if _PS_EXCL is None:
            return None
        try:
            g = _PS_EXCL(global_excl.get("names"), global_excl.get("patterns"))
            ex = mapping.get("exclusions") or {}
            local = _PS_EXCL(ex.get("names"), ex.get("patterns"))
            eff = g.merged_with(local)
            return eff.fingerprint() if eff else None
        except Exception:
            return None

    def _mappings_invalidated_by_globals(self, config_path, new_globals,
                                         exclude_source=None):
        """Renvoie la liste des sources de mappings de `config_path` qui seraient
        RÉELLEMENT invalidés si on remplaçait ses exclusions globales par
        `new_globals` : c.-à-d. les mappings actuellement « prêts » (racine
        subtree_complete + empreinte stockée) dont l'empreinte ne correspondrait
        PLUS sous les nouvelles globales. Un mapping qui a déjà les bons filtres
        (empreinte inchangée) n'est PAS listé — on ne l'invalidera pas. Ne modifie
        rien (simulation)."""
        cache = self._read_cache_for(config_path)
        if not cache:
            return []
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return []
        maps = raw if isinstance(raw, list) else (raw.get("mappings", [])
               if isinstance(raw, dict) else [])
        excl_norm = os.path.normpath(exclude_source) if exclude_source else None
        hit = []
        for m in maps:
            if m.get("type") != "folder":
                continue
            src = os.path.normpath(m.get("source", ""))
            if src == excl_norm:
                continue
            entry = cache.get(src)
            if not (isinstance(entry, dict) and entry.get("subtree_complete")):
                continue   # pas prêt de toute façon -> rien à casser
            sig = entry.get("sig")
            stored_fp = sig.get("excl") if isinstance(sig, dict) else None
            new_fp = self._mapping_fp_with_globals(m, new_globals)
            if new_fp != stored_fp:
                hit.append(m.get("source", ""))
        return hit

    def _invalidate_other_mappings_in_file(self, config_path, exclude_source,
                                           new_globals):
        """Invalide SÉLECTIVEMENT (retire subtree_complete) les seuls mappings de
        `config_path` dont l'empreinte devient invalide sous `new_globals`. Les
        mappings qui gardent une empreinte valide (déjà les bons filtres, p. ex.
        après un aller-retour de transfert) sont LAISSÉS INTACTS. `exclude_source`
        (le mapping qu'on vient de transférer) est ignoré. Écriture atomique."""
        targets = set(os.path.normpath(s) for s in
                      self._mappings_invalidated_by_globals(
                          config_path, new_globals, exclude_source))
        if not targets:
            return
        try:
            local_cache.clear_complete(config_path, sorted(targets),
                                       self._cache_dir())
        except Exception:
            pass

    def _read_global_exclusions(self, config_path):
        """Lit les exclusions globales d'un fichier de mappings quelconque, sans
        altérer l'état de l'éditeur. Gère les deux formats (liste simple -> pas
        d'exclusions ; objet {exclusions, mappings})."""
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return {"names": [], "patterns": []}
        if isinstance(raw, dict):
            ex = raw.get("exclusions") or {}
            return {"names": ex.get("names", []) or [],
                    "patterns": ex.get("patterns", []) or []}
        return {"names": [], "patterns": []}

    def _do_move_mapping(self, idx, dest, src_account, copy_excl=False, src_excl=None):
        """Effectue le déplacement : entrée du mapping (A->B dans le JSON) + son
        sous-arbre de cache (copie vers B.cache, purge de A.cache). Écritures
        atomiques. Ne retire PAS l'entrée de self.mappings (fait par l'appelant
        après succès).

        Si copy_excl, écrit `src_excl` comme exclusions globales de B (les mappings
        déjà présents dans B verront alors leur amorçage invalidé — c'est le prix,
        accepté explicitement par l'utilisateur au dialogue de conflit)."""
        mapping = self.mappings[idx]
        source = mapping.get("source", "")

        # 1) Charger le JSON destination (ou structure vide) et y ajouter le mapping.
        dst_map = {"exclusions": {"names": [], "patterns": []}, "mappings": []}
        if os.path.exists(dest):
            try:
                with open(dest, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, list):
                    dst_map = {"exclusions": {"names": [], "patterns": []},
                               "mappings": raw}
                elif isinstance(raw, dict):
                    dst_map = raw
                    dst_map.setdefault("mappings", [])
                    dst_map.setdefault("exclusions", {"names": [], "patterns": []})
            except (OSError, ValueError):
                pass
        if copy_excl and src_excl is not None:
            dst_map["exclusions"] = {"names": list(src_excl.get("names", [])),
                                     "patterns": list(src_excl.get("patterns", []))}
        if sync_mode(mapping) == "twoway":
            # Deux sens : sous "sync_mappings", jamais sous "mappings" (le moteur
            # y lancerait un envoi).
            kept = dst_map.get("sync_mappings", [])
            if not isinstance(kept, list):
                raise ValueError(_("“sync_mappings” in the destination file is "
                                   "not a list."))
            dst_map["sync_mappings"] = kept + [mapping]
        else:
            dst_map["mappings"].append(mapping)
        tmp = dest + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dst_map, f, ensure_ascii=False, indent=2)
        os.replace(tmp, dest)

        # 1b) Si on a écrasé les exclusions de B, l'amorçage des mappings DÉJÀ
        #     présents dans B dont l'empreinte devient invalide est retiré
        #     (sélectivement — ceux qui gardent les bons filtres restent prêts).
        if copy_excl and os.path.exists(dest) and src_excl is not None:
            self._invalidate_other_mappings_in_file(dest, exclude_source=source,
                                                    new_globals=src_excl)

        # 2) Déplacer le sous-arbre de cache (seulement si A a un cache et que le
        #    mapping est un dossier — un 'file' ou un mapping jamais amorcé n'a
        #    rien à transférer). Un mapping deux sens n'a pas de cache d'envoi :
        #    son état est par fichier de mappings (premier passage = parcours
        #    complet).
        if mapping.get("type") != "folder" or sync_mode(mapping) == "twoway":
            return
        # Copie vers le cache de B (estampillé avec le compte s'il est neuf),
        # puis retrait du cache de A — base ou fichier, selon où chacun vit.
        if local_cache.move_subtree(self.config_path, dest, source,
                                    src_account, self._cache_dir()):
            self._cache_memo = None

    def on_remove(self):
        idx = self._selected_index()
        if idx is None:
            return
        removed = self.mappings.pop(idx)
        self._set_dirty(True)
        self._refresh_tree()
        self.status.set(_("Removed: {s}").format(s=removed["source"]))

    # ---------- Exclusions ----------
    def _edit_exclusions_dialog(self, title, current, context_label):
        """Ouvre une fenêtre modale pour éditer noms exacts + motifs.
        `current` est un dict {names: [...], patterns: [...]}.
        Retourne le nouveau dict, ou None si annulé."""
        dlg = tk.Toplevel(self)
        dlg.title(title)
        dlg.geometry("580x520")
        dlg.minsize(520, 460)
        dlg.transient(self)
        _safe_grab(dlg)

        result = {"value": None}

        # Boutons empilés EN PREMIER (côté bas), pour qu'ils soient toujours
        # réservés et jamais tronqués, même si le reste déborde.
        btns = ttk.Frame(dlg, padding=8)
        btns.pack(side="bottom", fill="x")

        ttk.Label(dlg, text=context_label, padding=(10, 8), wraplength=560,
                  foreground="#333333").pack(side="top", fill="x")

        help_txt = (
            _("• Exact names: one per line (e.g. .caltrash, trash, .Trash-1000). "
            "Case-insensitive. Excludes any folder OR file with that name.\n"
            "• Patterns: one per line, shell style (e.g. *.tmp, .Trash-*, ~*). "
            "The * matches any sequence of characters.")
        )
        ttk.Label(dlg, text=help_txt, padding=(10, 4), wraplength=560,
                  foreground="#666666", justify="left").pack(side="top", fill="x")

        body = ttk.Frame(dlg, padding=8)
        body.pack(side="top", fill="both", expand=True)

        # Colonne noms
        names_frame = ttk.LabelFrame(body, text=_("Exact names (one per line)"), padding=4)
        names_frame.pack(side="left", fill="both", expand=True, padx=(0, 4))
        names_text = tk.Text(names_frame, width=24, height=12, font=("monospace", 10))
        names_text.pack(side="top", fill="both", expand=True)
        names_text.insert("1.0", "\n".join(current.get("names", []) or []))

        # Colonne motifs
        pat_frame = ttk.LabelFrame(body, text=_("Patterns (one per line)"), padding=4)
        pat_frame.pack(side="left", fill="both", expand=True, padx=(4, 0))
        pat_text = tk.Text(pat_frame, width=24, height=12, font=("monospace", 10))
        pat_text.pack(side="top", fill="both", expand=True)
        pat_text.insert("1.0", "\n".join(current.get("patterns", []) or []))

        def on_ok():
            names = [l.strip() for l in names_text.get("1.0", "end").splitlines() if l.strip()]
            pats = [l.strip() for l in pat_text.get("1.0", "end").splitlines() if l.strip()]
            result["value"] = {"names": names, "patterns": pats}
            dlg.destroy()

        def on_cancel():
            dlg.destroy()

        ttk.Button(btns, text=_("Cancel"), command=on_cancel).pack(side="right", padx=2)
        ttk.Button(btns, text="OK", command=on_ok).pack(side="right", padx=2)

        self.wait_window(dlg)
        return result["value"]

    def on_edit_global_exclusions(self):
        new_ex = self._edit_exclusions_dialog(
            _("Global exclusions"),
            self.global_exclusions,
            _("These exclusions apply to ALL mappings. "
            "A folder or file whose name matches will be ignored during the sync.")
        )
        if new_ex is None:
            return
        self.global_exclusions = new_ex
        self._set_dirty(True)
        self._update_excl_summary()
        self._refresh_state_column()   # les exclusions globales changent -> tous les états
        self.status.set(_("Global exclusions updated."))
        self._warn_exclusions_during_pass()

    def on_edit_mapping_exclusions(self):
        idx = self._selected_index()
        if idx is None:
            return
        m = self.mappings[idx]
        current = m.get("exclusions") or {"names": [], "patterns": []}
        new_ex = self._edit_exclusions_dialog(
            _("Exclusions of this mapping"),
            current,
            _("These exclusions add to the global exclusions, ONLY for:\n{s}").format(s=m["source"])
        )
        if new_ex is None:
            return
        # Si les deux listes sont vides, on retire la clé pour garder le JSON propre.
        if not new_ex["names"] and not new_ex["patterns"]:
            m.pop("exclusions", None)
        else:
            m["exclusions"] = new_ex
        self._set_dirty(True)
        self._refresh_tree()
        self.status.set(_("Mapping exclusions updated."))
        self._warn_exclusions_during_pass()

    def _warn_exclusions_during_pass(self):
        """Un passage en cours garde les exclusions lues à son départ : les
        nouvelles ne s'appliquent qu'au passage suivant, une fois le fichier
        enregistré. Le dire tout de suite, plutôt que de laisser croire qu'il
        en tient compte. Passage de cette fenêtre, ou d'ailleurs (temps réel,
        planification) : le verrou du moteur."""
        proc = getattr(self, "sync_process", None)
        running = proc is not None and proc.poll() is None
        if not running and not self._lock_is_busy():
            return
        dlg_info(self, _("A sync is running. It keeps the exclusions it read "
                         "when it started: these apply from the next pass, "
                         "once the mappings file is saved."),
                 title=_("Sync in progress"))

    # ---------- Planification (systemd) ----------
    def on_edit_schedule(self):
        if not _HAS_SCHEDULE:
            dlg_error(
                self,
                _("The schedule_manager.py module was not found.\n\n"
                "Place it next to proton_mapping_editor.py to manage the "
                "schedule from this interface."),
                title=_("Missing module"))
            return
        path = self.config_path or schedule_manager.read_service_mappings_path()
        if not path:
            dlg_info(
                self,
                _("No mappings file is open and no schedule is installed. "
                "Open or save a mappings file to configure one."),
                title=_("No file"))
            return
        ScheduleDialog(self, path)


    # ---------- Temps réel (démons systemd --user) ----------
    def on_edit_realtime(self):
        if not _HAS_REALTIME:
            dlg_error(
                self,
                _("The realtime_manager.py module was not found.\n\n"
                "Place it next to proton_mapping_editor.py to manage "
                "real-time from this interface."),
                title=_("Missing module"))
            return
        path = self.config_path or realtime_manager.read_units_mappings_path()
        if not path:
            dlg_info(
                self,
                _("No mappings file is open and no real-time service is "
                "installed. Open or save a mappings file to configure one."),
                title=_("No file"))
            return
        RealtimeDialog(self, path)

    def _paint_cli_unusable(self):
        """Peint les indicateurs de la fenêtre principale quand le binaire du
        CLI est INUTILISABLE (absent, dossier au lieu du fichier, non exécutable).

        POINT UNIQUE, partagé par la sonde de démarrage et par la fenêtre
        Configuration. Jusqu'en 1.25.3 la Configuration n'avait pas ce garde-fou :
        elle sondait la session malgré tout, concluait « session expirée ou
        verrouillée » — la sonde échoue faute de binaire à exécuter, pas parce
        que le jeton a expiré — puis écrasait, par ce faux diagnostic, celui que
        la fenêtre principale affichait correctement. Trois affichages, deux
        verdicts contradictoires pour une seule et même cause.

        À n'appeler que depuis le fil principal (Tk n'est pas thread-safe)."""
        if hasattr(self, "auth_status"):
            self.auth_status.set(_("🔑 Proton Drive CLI: unusable"))
            self.auth_label.config(foreground="#d2294b")
        if hasattr(self, "status"):
            self.status.set(_("Proton CLI binary unusable — open "
                              "“⚙ Configuration…” to check its path."))
            self._auth_error_in_status = True

    def _set_auth_state(self, ok):
        """Peint le TÉMOIN de connexion (bas droite) : vert « connecté — <compte> »
        ou rouge « session expirée ». Point unique — tous les indicateurs d'auth
        (sonde de démarrage, résultat réel d'un passage, retour de connexion)
        passent par ici."""
        self._cli_ok = bool(ok)
        if not hasattr(self, "auth_status"):
            return
        user = self._account_email   # le VRAI compte, pas le nom du fichier
        txt = self._cli_text(ok)
        if ok:
            self.auth_label.config(foreground="#1a9e57")
            # Effacer un message d'erreur d'auth PÉRIMÉ en barre d'état : sans
            # ça, le témoin repasse au vert mais « session indisponible » reste
            # affiché — contradiction constatée en production.
            if getattr(self, "_auth_error_in_status", False) and hasattr(self, "status"):
                self.status.set(_("Connected to Proton."))
                self._auth_error_in_status = False
        else:
            self.auth_label.config(foreground="#d2294b")
        self.auth_status.set(txt)

    def _cli_text(self, ok):
        """Texte du témoin du CLI — le MÊME dans la fenêtre principale et dans
        la Configuration, et de même forme que celui de la sonde d'événements :
        depuis qu'il y a deux connexions, chacune est nommée."""
        user = self._account_email
        if ok:
            return (_("🔑 Proton Drive CLI: connected to {u}").format(u=user)
                    if user else _("🔑 Proton Drive CLI: connected"))
        return _("🔑 Proton Drive CLI: session expired or locked")

    def on_proton_login(self):
        """Ouvre le dialogue de connexion Proton (authentification par navigateur).
        Aucun identifiant ne transite par ce logiciel : le CLI ouvre le navigateur,
        l'utilisateur s'y authentifie, et on ne fait que diffuser la sortie du CLI
        (URL de secours + message de succès)."""
        if not _HAS_REALTIME:
            dlg_error(self, _("The realtime_manager.py module was not found."),
                      title=_("Missing module"))
            return
        ProtonLoginDialog(self, on_done=self._refresh_auth_indicator)

    def _mark_auth_disconnected(self):
        """Force l'indicateur d'auth à « non connecté », d'après le RÉSULTAT RÉEL
        d'un passage (tag [auth-failed]). Fait autorité sur la sonde de démarrage,
        qui peut donner un faux positif (token Proton en cache côté CLI)."""
        self._set_auth_state(False)
        if hasattr(self, "status"):
            self.status.set(_("Proton authentication failed during the run — "
                "open “⚙ Configuration…” to renew the session."))
            self._auth_error_in_status = True

    def _mark_auth_connected(self):
        """Force l'indicateur à « connecté », d'après le SUCCÈS RÉEL d'un passage :
        si le moteur a synchronisé, la session Proton est forcément valide. Corrige
        un éventuel faux « session expirée » peint par une sonde concurrente pendant
        le passage."""
        self._set_auth_state(True)

    def _refresh_auth_indicator(self):
        """Met à jour le témoin d'auth ET la barre d'état selon l'état de la
        session (sonde FIABILISÉE : sérialisée + reprise). Appelée après une
        (dé)connexion : efface le message « session indisponible » dès que la
        connexion réussit."""
        def work():
            ok = self._check_auth_settled()
            if ok is None:
                return
            def apply():
                self._set_auth_state(ok)
                if hasattr(self, "status"):
                    if ok:
                        self.status.set(_("Connected to Proton."))
                        self._auth_error_in_status = False
                    else:
                        self.status.set(_("Proton session unavailable (expired token "
                            "or locked keyring) — open “⚙ Configuration…” to sign in."))
                        self._auth_error_in_status = True
            self._ui(apply)
        threading.Thread(target=work, daemon=True).start()

    # ---------- Sonde d'événements (synchro deux sens) ----------
    # Sa session se vérifie par twoway_events.check_session — la logique que le
    # moteur emploie avant chaque passage — et la réponse est consignée dans
    # probe-status.json, que l'icône lit aussi. Une bonne réponse récente est
    # réutilisée ; un échec ne l'est jamais.

    PROBE_MIN_INTERVAL = 30   # s entre deux vérifications non forcées

    def _twoway_mappings(self):
        """Les mappings deux sens de la liste affichée — la même règle que le
        reste de l'éditeur (sync_mode) : les lignes « ⇄ », celles que
        l'enregistrement écrit sous « sync_mappings » et que le moteur lance.
        La liste, et non le fichier : la ligne de la sonde suit ce qu'on voit,
        avant même l'enregistrement."""
        return [m for m in self.mappings if sync_mode(m) == "twoway"]

    def _probe_wanted(self):
        """La ligne de la sonde : pour un mapping deux sens (elle en a besoin)
        ou un mapping dossier à sens unique (elle vérifie son dossier Proton)."""
        return _TWE is not None and (
            bool(self._twoway_mappings())
            or any(m.get("type") == "folder" for m in self.mappings))

    def _probe_needs_login(self, doc):
        """True quand une connexion de la sonde réglerait le problème."""
        if not isinstance(doc, dict):
            return False
        return (doc.get("state") == "signed-out"
                or (doc.get("state") == "signed-in"
                    and doc.get("same_account") is False))

    def _probe_text(self, doc):
        """(texte, couleur) de la ligne de la sonde. Vert : la synchro deux
        sens peut tourner ; orange : elle est en pause, avec la cause. Sans
        mapping deux sens, la sonde ne fait que vérifier les dossiers Proton des
        mappings à sens unique : sa panne coupe cette vérification, rien
        d'autre ; non installée, ce n'est pas une panne (gris)."""
        ok, warn = "#1a9e57", "#e8a200"
        if not isinstance(doc, dict):
            return _("🔑 Events probe: checking…"), "#555577"
        state = doc.get("state")
        primary = doc.get("primary") or ""
        if state == "signed-in" and doc.get("same_account") is not False:
            return (_("🔑 Events probe: connected to {u}").format(u=primary), ok)
        if not self._twoway_mappings():
            return self._probe_text_one_way(state, primary, doc, warn)
        if state == "signed-in":
            return (_("🔑 Events probe: connected to another account ({u}) — "
                      "two-way sync paused").format(u=primary), warn)
        if state == "signed-out" and doc.get("rejected"):
            return (_("🔑 Events probe: session refused by Proton — two-way "
                      "sync paused"), warn)
        if state == "signed-out":
            return (_("🔑 Events probe: not signed in — two-way sync paused"), warn)
        if state == "no-answer":
            return (_("🔑 Events probe: not answering (network or Proton) — "
                      "two-way sync paused"), warn)
        if state == "missing":
            return (_("🔑 Events probe: not installed — two-way sync paused"), warn)
        if state == "too-old":
            return (_("🔑 Events probe: too old, install the current one — "
                      "two-way sync paused"), warn)
        return (_("🔑 Events probe: not working — two-way sync paused"), warn)

    @staticmethod
    def _probe_text_one_way(state, primary, doc, warn):
        """_probe_text sans mapping deux sens : ce que la panne coupe, c'est
        la vérification des dossiers Proton des mappings à sens unique."""
        if state == "missing":
            return (_("🔑 Events probe: not installed — the Proton folders of "
                      "the mappings are not checked"), "#555577")
        if state == "signed-in":
            return (_("🔑 Events probe: connected to another account ({u}) — "
                      "the Proton folders of the mappings are not checked"
                      ).format(u=primary), warn)
        if state == "signed-out":
            return (_("🔑 Events probe: not signed in — the Proton folders of "
                      "the mappings are not checked"), warn)
        if state == "no-answer":
            return (_("🔑 Events probe: not answering (network or Proton) — "
                      "the Proton folders of the mappings are not checked"), warn)
        if state == "too-old":
            return (_("🔑 Events probe: too old, install the current one — the "
                      "Proton folders of the mappings are not checked"), warn)
        return (_("🔑 Events probe: not working — the Proton folders of the "
                  "mappings are not checked"), warn)

    def _paint_probe_line(self, doc):
        """Peint la ligne de la sonde (fil principal seulement). Vide quand le
        fichier ouvert n'a aucun mapping deux sens : la ligne reste en place."""
        if not hasattr(self, "probe_status"):
            return
        if not self._probe_wanted():
            self.probe_status.set("")
            self.probe_btn.pack_forget()
            self.probe_install_btn.pack_forget()
            return
        if (isinstance(doc, dict) and doc.get("state") == "signed-in"
                and self._account_email):
            # Comparer avec l'adresse ACTUELLE du CLI, pas avec celle connue
            # au moment où la réponse a été consignée.
            doc = dict(doc, same_account=_TWE.same_account(
                self._account_email, doc.get("emails") or ()))
        self._probe_doc = doc
        text, color = self._probe_text(doc)
        installed = doc.get("install") if isinstance(doc, dict) else None
        other = (_TWE is not None and isinstance(installed, (list, tuple))
                 and installed[0] == _TWE.PROBE_OTHER)
        if other:
            # Une autre version que celle attendue : le dire, même connectée.
            text = _("🔑 Events probe: version {v} installed, {e} expected"
                     ).format(v=installed[1], e=_TWE.PROBE_VERSION)
            color = "#e8a200"
        self.probe_status.set(text)
        self.probe_label.config(foreground=color)
        install = other or (isinstance(doc, dict)
                            and doc.get("state") in ("missing", "too-old"))
        if install:
            self.probe_btn.pack_forget()
            self.probe_install_btn.pack(side="right", anchor="se", padx=(0, 4))
        elif self._probe_needs_login(doc):
            self.probe_install_btn.pack_forget()
            self.probe_btn.pack(side="right", anchor="se", padx=(0, 4))
        else:
            self.probe_btn.pack_forget()
            self.probe_install_btn.pack_forget()

    def _refresh_probe_line(self, force=False):
        """Vérifie la session de la sonde en arrière-plan, puis repeint. Sans
        ``force``, au plus une vérification toutes les PROBE_MIN_INTERVAL s, et
        une bonne réponse récente est reprise telle quelle."""
        if not self._probe_wanted():
            self._ui(lambda: self._paint_probe_line(None))
            return
        # Tout de suite, le dernier état connu (la ligne peut venir d'apparaître,
        # à l'ouverture d'un fichier) ; la vérification le remplace ensuite.
        known = self._probe_doc or _TWE.read_status()
        self._ui(lambda: self._paint_probe_line(known))
        # La comparaison des comptes demande l'adresse du CLI : tant que le
        # témoin du CLI n'a pas conclu, on attend — sa vérification rappelle
        # cette méthode une fois l'adresse connue.
        if not force and self._cli_ok is None:
            return
        # Le délai minimal ne vaut que pour une réponse qui parle du compte
        # actuel du CLI : sinon, on revérifie tout de suite.
        same_cli = (isinstance(known, dict)
                    and known.get("cli_account") == self._account_email)
        now = time.time()
        if (not force and same_cli
                and now - self._probe_last < self.PROBE_MIN_INTERVAL):
            return
        self._probe_last = now

        def work():
            # Une vérification FORCÉE (après une installation, une connexion)
            # attend la fin de celle en cours : abandonnée, elle laissait la
            # ligne sur l'ancien état jusqu'au prochain événement. Une
            # vérification ordinaire, elle, s'efface devant celle qui tourne.
            if not self._probe_lock.acquire(blocking=bool(force)):
                return
            try:
                doc = _TWE.check_session(self._account_email, force=force)
                if isinstance(doc, dict):
                    # Lue sur disque tant que le binaire ne change pas : ne
                    # lance --version qu'une fois par binaire.
                    doc = dict(doc, install=_TWE.probe_install_state())
            except Exception:
                doc = None
            finally:
                self._probe_lock.release()
            if doc is not None:
                self._ui(lambda: self._paint_probe_line(doc))
        threading.Thread(target=work, daemon=True).start()

    # Ce qui, dans une réponse consignée, change la ligne affichée.
    _PROBE_SHOWN = ("state", "primary", "emails", "rejected", "reason")

    def _follow_probe_status(self):
        """Tic de 30 s : relit la réponse consignée dans probe-status.json,
        SANS solliciter la sonde, et repeint la ligne si elle dit autre chose
        que ce qui est affiché. Seule une réponse plus récente que celle
        affichée compte : une vérification faite ici à l'instant ne doit pas
        être défaite par un fichier plus ancien."""
        if _TWE is None or not hasattr(self, "probe_status"):
            return
        if not self._probe_wanted():
            return
        doc = _TWE.read_status()
        if not isinstance(doc, dict):
            return
        shown = self._probe_doc if isinstance(self._probe_doc, dict) else {}
        try:
            newer = float(doc.get("ts") or 0) > float(shown.get("ts") or 0)
        except (TypeError, ValueError):
            newer = False
        if not newer:
            return
        if all(doc.get(k) == shown.get(k) for k in self._PROBE_SHOWN):
            # Même réponse, plus récente : rien à repeindre, mais on retient
            # son heure pour les comparaisons suivantes.
            self._probe_doc = dict(shown, ts=doc.get("ts"))
            return
        if "install" in shown:
            # L'état du binaire ne vient pas de ce fichier : on garde celui
            # qui est affiché.
            doc = dict(doc, install=shown["install"])
        self._paint_probe_line(doc)

    def _reread_probe_line(self):
        """Après un passage : le moteur a consigné ce que la sonde a répondu ;
        on le relit sans la solliciter de nouveau."""
        if self._probe_wanted():
            doc = _TWE.read_status()
            if doc is not None:
                self._paint_probe_line(doc)

    def on_install_probe(self, parent=None, on_done=None, sign_in_here=False):
        """« Installer la sonde » : la télécharge depuis la release du projet,
        en vérifie l'empreinte et la version, la met en place (le même geste
        que --install-probe). Le téléchargement tourne dans un fil ; la barre
        d'état suit, relevée par le fil principal."""
        if _TWE is None:
            return
        parent = parent or self
        if not dlg_confirm(parent, _(
                "The events probe {v} is downloaded from the release of this "
                "project on GitHub (about 90 MB), checked against the "
                "fingerprint this version of the application expects, and put "
                "next to the scripts. The probe that was there, if any, is "
                "kept beside it.\n\n{u}\n\nDownload it now?").format(
                    v=_TWE.PROBE_VERSION, u=_TWE.probe_download_url()),
                title=_("Install the events probe"),
                ok_text=_("Download")):
            return
        self.probe_install_btn.config(state="disabled")
        self.status.set(_("Downloading the events probe…"))

        def progress(done, total):
            if total:
                pct = int(done * 100 / total)
                self._ui(lambda: self.status.set(_(
                    "Downloading the events probe… {p} %").format(p=pct)))

        def work():
            try:
                result = _TWE.install_probe(progress=progress)
            except Exception as exc:
                result = (False, str(exc), None)
            # Installée : sa session (gardée dans le trousseau, pas dans le
            # fichier) dit s'il reste à la connecter. Dans le fil : la sonde
            # répond en quelques secondes.
            doc = None
            if result[0]:
                try:
                    doc = _TWE.check_session(self._account_email, force=True)
                    if isinstance(doc, dict):
                        # Dans ce fil : --version est lancé une fois par
                        # binaire, et celui-ci vient de changer.
                        doc = dict(doc, install=_TWE.probe_install_state())
                except Exception:
                    doc = None
            self._ui(lambda: finish(*result, doc=doc))

        def finish(ok, message, _path, doc=None):
            self.probe_install_btn.config(state="normal")
            if doc is not None:
                # La ligne dit l'état de la sonde AVANT la boîte ci-dessous :
                # sinon elle restait sur « à installer » tant que la boîte
                # était ouverte, alors que la barre d'état disait « installée ».
                self._paint_probe_line(doc)
            if ok:
                # La barre d'état reste courte ; le chemin est dans la boîte.
                self.status.set(_("Events probe {v} installed.").format(
                    v=_TWE.PROBE_VERSION))
                advice = self._probe_install_advice(doc, sign_in_here)
                dlg_success(parent, message + ("\n\n" + advice if advice
                                               else ""),
                            title=_("Install the events probe"))
            else:
                self.status.set(_("The events probe was not installed."))
                dlg_error(parent, message, title=_("Install the events probe"))
            if doc is None:
                # Rien n'a pu être demandé à la sonde dans le fil : on le fait
                # maintenant. Sinon la ligne est déjà à jour.
                self._refresh_probe_line(force=True)
            if on_done:
                on_done(ok)
        threading.Thread(target=work, daemon=True).start()

    def _probe_install_advice(self, doc, sign_in_here=False):
        """La phrase qui suit « installée » : déjà connectée, à connecter, ou
        rien quand sa session n'a pas pu être lue (la ligne de la sonde dit
        alors pourquoi). `sign_in_here` : l'installation vient de la page de
        l'assistant, dont le bouton est « Se connecter… »."""
        if not isinstance(doc, dict):
            return ""
        if self._probe_needs_login(doc):
            if sign_in_here:
                if doc.get("state") == "signed-in":
                    return _("It is signed in to another account ({u}): sign "
                             "it in with the CLI's account, “Sign in…” on this "
                             "page.").format(u=doc.get("primary") or "")
                return _("Next, sign it in to your Proton account: “Sign in…” "
                         "on this page.")
            if doc.get("state") == "signed-in":
                return _("It is signed in to another account ({u}): sign it "
                         "in with the CLI's account, “🔑 Sign in to Proton” "
                         "on the line of the probe.").format(
                             u=doc.get("primary") or "")
            return _("Next, sign it in to your Proton account: “🔑 Sign in to "
                     "Proton” on the line of the probe.")
        if doc.get("state") == "signed-in":
            return _("It is already signed in to {u}.").format(
                u=doc.get("primary") or "")
        return ""

    def _sign_in_steps(self, probe_doc=None):
        """Les connexions à refaire, dans l'ordre : le CLI s'il est déconnecté,
        puis la sonde (déconnectée d'abord si elle l'est sur un autre compte).
        Rien de déconnecté : la connexion du CLI, comme avant."""
        steps = []
        if self._cli_ok is False:
            steps.append((_("Proton Drive CLI"),
                          realtime_manager.auth_login_command()))
        doc = probe_doc if probe_doc is not None else self._probe_doc
        if self._probe_wanted() and self._probe_needs_login(doc):
            if doc.get("state") == "signed-in":
                steps.append((_("Events probe — sign out of the other account"),
                              _TWE.logout_command()))
            steps.append((_("Events probe"), _TWE.login_command()))
        if not steps:
            steps.append((_("Proton Drive CLI"),
                          realtime_manager.auth_login_command()))
        return steps

    def on_sign_in_all(self, parent=None, on_done=None):
        """« Se connecter à Proton » : ne refait que les connexions coupées."""
        if not _HAS_REALTIME:
            dlg_error(self, _("The realtime_manager.py module was not found."),
                      title=_("Missing module"))
            return

        def done():
            self._refresh_auth_indicator()
            self._refresh_probe_line(force=True)
            if on_done:
                on_done()
        ProtonLoginDialog(parent or self, on_done=done,
                          steps=self._sign_in_steps())

    def _tray_running(self):
        """True si l'applet de barre des tâches tourne déjà pour CET utilisateur
        (évite une double icône au lancement)."""
        try:
            r = subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", "tray_indicator.py"],
                               capture_output=True)
            return r.returncode == 0
        except Exception:
            return False

    def _apply_tray_setting(self, enabled):
        """Applique le réglage « icône de barre des tâches » : gère le fichier
        d'autostart (~/.config/autostart) et démarre l'applet immédiatement à
        l'activation. À la désactivation, RIEN à tuer : l'applet relit le
        réglage à chaque rafraîchissement et s'éteint d'elle-même."""
        desktop_path = os.path.expanduser(
            "~/.config/autostart/proton-drive-sync-tray.desktop")
        tray_script = os.path.join(APP_DIR, "tray_indicator.py")
        if enabled:
            try:
                os.makedirs(os.path.dirname(desktop_path), exist_ok=True)
                content = (
                    "[Desktop Entry]\n"
                    "Type=Application\n"
                    "Name=Proton Drive Sync — status icon\n"
                    "Name[fr]=Synchro Proton Drive — icône d'état\n"
                    f"Exec={sys.executable} {tray_script}\n"
                    f"Icon={os.path.join(APP_DIR, 'tray_connected.png')}\n"
                    "Comment=Status icon for the Proton Drive sync daemons\n"
                    "Comment[fr]=Icône d'état des démons de synchro Proton Drive\n"
                    "X-GNOME-Autostart-enabled=true\n")
                tmp = desktop_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(content)
                os.replace(tmp, desktop_path)
            except OSError:
                pass   # l'autostart est un confort ; le lancement direct suit
            if not self._tray_running():
                try:
                    subprocess.Popen([sys.executable, tray_script],
                                     cwd=APP_DIR, start_new_session=True)
                except Exception:
                    pass
        else:
            try:
                if os.path.exists(desktop_path):
                    os.remove(desktop_path)
            except OSError:
                pass

    _LAUNCHER_NAME = "proton-drive-sync.desktop"

    def _launcher_menu_path(self):
        return os.path.expanduser(
            "~/.local/share/applications/" + self._LAUNCHER_NAME)

    def _desktop_dir(self):
        """Dossier Bureau de l'utilisateur (xdg-user-dir, repli ~/Desktop)."""
        try:
            r = subprocess.run(["xdg-user-dir", "DESKTOP"],
                               capture_output=True, text=True, timeout=5)
            d = (r.stdout or "").strip()
            if d and os.path.isdir(d):
                return d
        except (OSError, subprocess.SubprocessError):
            pass
        return os.path.expanduser("~/Desktop")

    def _launcher_desktop_path(self):
        return os.path.join(self._desktop_dir(), self._LAUNCHER_NAME)

    @staticmethod
    def _desktop_exec_quote(arg):
        """Quote un argument pour la ligne Exec d'un .desktop selon la spec
        Desktop Entry : guillemets doubles si l'argument contient un caractère
        réservé, avec échappement de " ` $ \\ . Sans quoi un chemin de mappings
        contenant une espace produisait un lanceur au 3e argument tronqué
        (« /home/x/Mes » au lieu de « /home/x/Mes documents/m.json »), et faussait
        la détection de cible de _launcher_existing_target."""
        if arg and all(c not in ' \t\n"\'\\`$<>~|&;()*?#' for c in arg):
            return arg
        esc = (arg.replace('\\', '\\\\').replace('"', '\\"')
                  .replace('`', '\\`').replace('$', '\\$'))
        return '"' + esc + '"'

    def _launcher_content(self, target_path=None):
        """Contenu du .desktop. `target_path` : fichier de mappings à ouvrir
        (Exec avec argument), ou None (éditeur vide). Catégorie Network
        (menu « Internet »). Grâce à l'instance unique, cliquer le lanceur
        remonte la fenêtre existante plutôt que d'en ouvrir une seconde."""
        editor = os.path.join(APP_DIR, "proton_mapping_editor.py")
        icon = os.path.join(APP_DIR, "icone.png")
        q = self._desktop_exec_quote
        exec_line = f"{q(sys.executable)} {q(editor)}"
        if target_path:
            exec_line += f" {q(target_path)}"
        return (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Version=1.0\n"
            "Name=Proton Drive Sync\n"
            "Name[fr]=Synchro Proton Drive\n"
            "Name[de]=Proton Drive Synchronisierung\n"
            "Name[es]=Sincronización de Proton Drive\n"
            "Name[it]=Sincronizzazione Proton Drive\n"
            "Name[pt]=Sincronização do Proton Drive\n"
            "Comment=Folder sync to Proton Drive\n"
            "Comment[fr]=Synchronisation de dossiers vers Proton Drive\n"
            "Comment[de]=Ordner-Synchronisierung mit Proton Drive\n"
            "Comment[es]=Sincronización de carpetas con Proton Drive\n"
            "Comment[it]=Sincronizzazione di cartelle con Proton Drive\n"
            "Comment[pt]=Sincronização de pastas com o Proton Drive\n"
            f"Exec={exec_line}\n"
            f"Icon={icon}\n"
            "Terminal=false\n"
            "Categories=Network;\n")

    def _write_desktop_file(self, path, content, trusted=False):
        """Écrit un .desktop (atomique, +x). Si trusted, tente de le marquer
        « fiable » (gio) pour éviter l'avertissement du bureau sur le Bureau."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
        os.chmod(path, 0o755)                     # certains bureaux exigent +x
        if trusted:
            try:
                subprocess.run(["gio", "set", path, "metadata::trusted", "true"],
                               capture_output=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass

    def _launcher_existing_target(self):
        """True si un lanceur existant (menu ou bureau) a un ARGUMENT après le
        script (donc une cible « mapping courant ») — sert à pré-régler la case
        cible pour que ré-enregistrer soit idempotent."""
        for p in (self._launcher_menu_path(), self._launcher_desktop_path()):
            try:
                with open(p, encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("Exec="):
                            # shlex.split gère les guillemets doubles (cf.
                            # _desktop_exec_quote) : un chemin à espaces reste UN
                            # seul token. python + éditeur = 2 tokens ; un 3e =
                            # cible « mapping courant ». split() naïf recomptait
                            # faux dès qu'un chemin contenait une espace.
                            try:
                                return len(shlex.split(line[5:].strip())) >= 3
                            except ValueError:
                                return len(line[5:].split()) >= 3
            except OSError:
                continue
        return False

    def _apply_launcher_setting(self, menu_enabled, desktop_enabled, target_path):
        """Crée/retire le lanceur dans le MENU (~/.local/share/applications) et/ou
        sur le BUREAU. `target_path` : mappings à ouvrir, ou None (éditeur vide).
        L'existence des fichiers EST l'état (aucun réglage persistant). Tolérant
        (confort : silencieux en cas d'échec)."""
        content = self._launcher_content(target_path)
        menu_path = self._launcher_menu_path()
        desktop_path = self._launcher_desktop_path()
        try:
            if menu_enabled:
                self._write_desktop_file(menu_path, content)
            elif os.path.exists(menu_path):
                os.remove(menu_path)
        except OSError:
            pass
        try:
            if desktop_enabled:
                self._write_desktop_file(desktop_path, content, trusted=True)
            elif os.path.exists(desktop_path):
                os.remove(desktop_path)
        except OSError:
            pass
        # Rafraîchir le cache du menu si l'outil est présent (sinon le bureau
        # rattrape à son prochain scan). Silencieux.
        try:
            subprocess.run(["update-desktop-database",
                            os.path.dirname(menu_path)],
                           capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


    def on_configuration(self):
        """Dialogue UNIFIÉ des préférences : compte Proton (connexion), langue et
        réglages d'installation (NAS, extensions) — un seul bouton dans la barre
        d'outils au lieu de trois. Langue et réglages sont persistés dans
        settings.json et s'appliquent au prochain lancement ; la connexion
        Proton, elle, agit immédiatement (le témoin en bas à droite se met à
        jour)."""
        dlg = tk.Toplevel(self)
        dlg.title(_("Configuration"))
        dlg.transient(self)
        # Construite CACHÉE : la taille définitive dépend du contenu et n'est
        # calculable qu'une fois tout créé (dimensionnement résolution-conscient,
        # plus bas). Sans ce withdraw, la fenêtre s'affichait à sa taille
        # « naturelle » puis était redimensionnée -> saut visible à l'ouverture.
        # Le grab est posé APRÈS le deiconify : une fenêtre non affichée ne peut
        # pas recevoir de grab (« grab failed: window not viewable »).
        dlg.withdraw()
        dlg.resizable(True, True)

        # Barre de boutons FIXE en bas (hors zone défilante), packée en PREMIER
        # (side=bottom) : toujours réservée et visible, quelle que soit la hauteur
        # du contenu ou la résolution de l'écran (cas basse résolution où le bas
        # débordait auparavant).
        btns = ttk.Frame(dlg, padding=(14, 8))
        btns.pack(side="bottom", fill="x")

        # Contenu DÉFILANT : Canvas + Scrollbar verticale ; `frm` (inchangé pour
        # toutes les sections ci-dessous) est ancré dans le canvas.
        _outer = ttk.Frame(dlg)
        _outer.pack(side="top", fill="both", expand=True)
        _canvas = tk.Canvas(_outer, highlightthickness=0)
        _vsb = ttk.Scrollbar(_outer, orient="vertical", command=_canvas.yview)
        _canvas.configure(yscrollcommand=_vsb.set)
        _vsb.pack(side="right", fill="y")
        _canvas.pack(side="left", fill="both", expand=True)
        frm = ttk.Frame(_canvas, padding=14)
        _win = _canvas.create_window((0, 0), window=frm, anchor="nw")
        frm.bind("<Configure>",
                 lambda e: _canvas.configure(scrollregion=_canvas.bbox("all")))
        _canvas.bind("<Configure>",
                     lambda e: _canvas.itemconfigure(_win, width=e.width))
        # Molette (X11 : Button-4/5 ; sinon MouseWheel). bind_all le temps du
        # dialogue, retiré à sa fermeture pour ne pas affecter les autres fenêtres.
        def _wheel(e):
            n = getattr(e, "num", None)
            d = -1 if n == 4 else (1 if n == 5 else
                                   (int(-e.delta / 120) if getattr(e, "delta", 0) else 0))
            _canvas.yview_scroll(d, "units")
        for _seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            _canvas.bind_all(_seq, _wheel)

        def _unbind_wheel(e):
            if e.widget is dlg:
                for s in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                    try:
                        _canvas.unbind_all(s)
                    except tk.TclError:
                        pass
        dlg.bind("<Destroy>", _unbind_wheel)

        def help_btn(parent, key):
            # Aide parentée AU DIALOGUE (et pas à la fenêtre principale), sinon
            # elle s'empile SOUS ce dialogue modal (bug constaté). Le grab est
            # repris au retour (la boîte d'aide l'a consommé en se fermant).
            def show(k=key):
                self._show_help(k, parent=dlg)
                try:
                    dlg.grab_set()
                except tk.TclError:
                    pass
            ttk.Button(parent, text="?", width=2, command=show).pack(side="left", padx=(4, 0))

        # Chemin réellement lu (paths.settings_path). Lecture seule : ce n'est
        # pas un réglage saisi dans cette fenêtre.
        try:
            import paths as _paths
            _settings_file = _paths.settings_path()
        except Exception:
            _settings_file = ""
        if _settings_file:
            loc = ttk.LabelFrame(frm, text=_("Settings file"), padding=10)
            loc.pack(fill="x", pady=(0, 10))
            ttk.Label(loc, text=_("Settings file in use:")).pack(anchor="w")
            # Texte simple : rien à saisir ici. Le Label garde sa chaîne lui-même
            # (une StringVar locale était collectée et la case restait vide).
            ttk.Label(loc, text=_settings_file, wraplength=560,
                      justify="left").pack(anchor="w", fill="x")

        # ---- Section Compte Proton ----
        if _HAS_REALTIME:
            acct = ttk.LabelFrame(frm, text=_("Proton account"), padding=10)
            acct.pack(fill="x", pady=(0, 10))
            acct_var = tk.StringVar(value=_("Checking…"))
            acct_label = ttk.Label(acct, textvariable=acct_var)
            acct_label.pack(anchor="w")
            # Ligne de la sonde d'événements AU-DESSUS de celle du CLI — même
            # ordre que dans la fenêtre principale (demandé) —, puis
            # l'explication des deux connexions : seulement si le fichier
            # ouvert a au moins un mapping deux sens.
            probe_wanted = self._probe_wanted()
            if probe_wanted:
                probe_var = tk.StringVar(value=_("🔑 Events probe: checking…"))
                probe_label = ttk.Label(acct, textvariable=probe_var,
                                        wraplength=560, justify="left")
                probe_label.pack(anchor="w", pady=(0, 2), before=acct_label)
                ttk.Label(acct, text=TWO_SIGN_INS_TEXT(), wraplength=560,
                          justify="left", foreground="#555577").pack(
                              anchor="w", fill="x", pady=(6, 0))

            def paint_probe():
                if not probe_wanted:
                    return
                def work():
                    try:
                        doc = _TWE.check_session(self._account_email, force=True)
                    except Exception:
                        doc = None
                    def apply_probe():
                        text, color = self._probe_text(doc)
                        probe_var.set(text)
                        probe_label.config(foreground=color)
                        self._paint_probe_line(doc)   # ligne principale aussi
                    try:
                        self._ui(apply_probe)
                    except tk.TclError:
                        pass
                threading.Thread(target=work, daemon=True).start()

            def paint_acct():
                # 1.25.4 — GARDE-FOU BINAIRE, AVANT toute sonde. « --check-auth »
                # échoue aussi quand le binaire est absent, qu'il désigne un
                # dossier ou qu'il n'est pas exécutable : il n'y a alors rien à
                # exécuter, et conclure « session expirée » envoie l'utilisateur
                # se reconnecter pour un problème qui n'a aucun rapport — le
                # bouton de connexion échouerait à son tour. Le contrôle est
                # instantané (os.path) : il reste dans le fil principal, sans
                # fil ni file d'attente.
                _motif = (appconfig.cli_unusable_reason(cli_path())
                          if _HAS_CONFIG else None)
                if _motif:
                    acct_var.set(_("🔑 Proton Drive CLI: unusable — fix the path "
                                   "below, then press OK"))
                    acct_label.config(foreground="#d2294b")
                    # Le bouton de connexion lance « proton-drive auth login »
                    # sur le réglage ENREGISTRÉ. Le laisser actif promettrait
                    # une connexion que le CLI ne peut pas établir : on le grise.
                    # Il se dégrise au prochain passage ici, donc après OK et
                    # réouverture de cette fenêtre — délibérément, car une
                    # saisie non enregistrée ne change pas ce qui s'exécutera.
                    btn_sign.config(state="disabled")
                    self._paint_cli_unusable()   # même verdict dans la fenêtre principale
                    return
                btn_sign.config(state="normal")
                def work():
                    # Sonde FIABILISÉE (sérialisée + reprise) : l'ancienne sonde
                    # directe entrait en course avec celle du <FocusIn> à
                    # l'ouverture du dialogue -> faux « session expirée » alors
                    # que le témoin venait d'être peint en vert (bug constaté).
                    ok = self._check_auth_settled()
                    if ok is None:
                        return   # pas conclu -> on garde « Vérification… »
                    def apply_state():
                        acct_var.set(self._cli_text(ok))
                        acct_label.config(
                            foreground="#1a9e57" if ok else "#d2294b")
                        self._set_auth_state(ok)   # témoin du bas, en même temps
                    try:
                        self._ui(apply_state)
                    except tk.TclError:
                        pass   # dialogue fermé entre-temps
                    # La sonde après le CLI : son adresse sert à comparer.
                    paint_probe()
                threading.Thread(target=work, daemon=True).start()

            def sign_in():
                # Parenté au dialogue -> reste AU-DESSUS ; à la fermeture du
                # dialogue de connexion, on reprend le grab et on repeint l'état.
                def done():
                    try:
                        dlg.grab_set()
                    except tk.TclError:
                        pass
                    paint_acct()
                    self._refresh_auth_indicator()
                # Ne refait que les connexions coupées : le CLI, puis la sonde.
                ProtonLoginDialog(dlg, on_done=done, steps=self._sign_in_steps())

            # 1.25.4 — référence conservée : paint_acct() grise ce bouton
            # quand le binaire enregistré est inutilisable.
            btn_sign = ttk.Button(acct, text=_("🔑 Sign in to Proton"),
                                  command=sign_in)
            btn_sign.pack(anchor="w", pady=(6, 0))
            paint_acct()

        # ---- Section Proton Drive CLI ----
        if _HAS_CONFIG:
            cli_frame = ttk.LabelFrame(frm, text=_("Proton Drive CLI"), padding=10)
            cli_frame.pack(fill="x", pady=(0, 10))
            crow = ttk.Frame(cli_frame); crow.pack(anchor="w", fill="x")
            ttk.Label(crow, text=_("Path to the proton-drive binary: ")).pack(side="left")
            cli_var = tk.StringVar(value=appconfig.proton_cli_path() or "")
            cli_entry = ttk.Entry(crow, textvariable=cli_var, width=34)
            cli_entry.pack(side="left")

            def browse_cli():
                """1.25.4 — Sélecteur de FICHIER, jamais de dossier : désigner le
                dossier au lieu du binaire est précisément l'erreur que la
                validation doit rattraper (voir cli_unusable_explanation), autant
                ne pas l'offrir. Et aucun filtre d'extension : un binaire n'en a
                pas, « *.json » masquerait le fichier cherché."""
                # Dossier de départ : ce que l'utilisateur VOIT dans le champ,
                # sinon le réglage enregistré, sinon (initialdir=None) le dossier
                # de l'application, choisi par pick_open_file lui-même.
                _depart = None
                for _candidat in ((cli_var.get() or "").strip(),
                                  appconfig.proton_cli_path() or ""):
                    if not _candidat:
                        continue
                    _d = os.path.dirname(os.path.abspath(
                        os.path.expanduser(_candidat)))
                    if os.path.isdir(_d):
                        _depart = _d
                        break
                _choisi = pick_open_file(
                    dlg, title=_("Choose the proton-drive binary"),
                    initialdir=_depart, json_only=False)
                if _choisi:
                    # Aucune validation ici : elle reste au bouton OK, en UN
                    # seul endroit (avec « Enregistrer quand même »). Le
                    # sélecteur ne peut rendre qu'un fichier existant ; le cas
                    # « non exécutable » est traité là-bas.
                    cli_var.set(_choisi)
            ttk.Button(crow, text="📁", width=3,
                       command=browse_cli).pack(side="left", padx=(4, 0))
            help_btn(crow, "proton-cli-path")

            # Disjoncteur d'envoi : le CLI peut rester bloqué indéfiniment en
            # fin de transfert (aucun temporisateur réseau armé). Sans ce
            # garde-fou, le verrou du moteur reste tenu et toute la
            # synchronisation s'arrête derrière, jusqu'à intervention manuelle.
            srow = ttk.Frame(cli_frame); srow.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(srow, text=_("Stop a frozen upload after (minutes): ")).pack(side="left")
            stall_var = tk.StringVar(value=str(appconfig.cli_stall_minutes()))
            ttk.Entry(srow, textvariable=stall_var, width=6).pack(side="left")
            ttk.Label(srow, text=_("  (0 = never)")).pack(side="left")
            help_btn(srow, "cli-stall-minutes")

            krow = ttk.Frame(cli_frame); krow.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(krow, text=_("Consecutive freezes before skipping a pass: ")).pack(side="left")
            kills_var = tk.StringVar(value=str(appconfig.cli_stall_max_kills()))
            ttk.Entry(krow, textvariable=kills_var, width=6).pack(side="left")
            ttk.Label(krow, text=_("  (0 = unlimited)")).pack(side="left")
            help_btn(krow, "cli-stall-max-kills")

            # Vignettes : cochée par défaut (comportement du CLI). Décochée,
            # le moteur passe --skip-thumbnails à chaque envoi.
            thumb_var = tk.BooleanVar(value=appconfig.create_thumbnails())
            trow = ttk.Frame(cli_frame); trow.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Checkbutton(trow, text=_("Create thumbnails when sending"),
                            variable=thumb_var).pack(side="left")
            help_btn(trow, "create-thumbnails")

            # Garde-fou de masse : allumé par défaut. Les deux seuils sont
            # toujours éditables, y compris quand la case est décochée, pour
            # qu'on puisse les préparer avant d'allumer le garde-fou.
            guard_frame = ttk.LabelFrame(frm, text=_("Mass deletion"), padding=10)
            guard_frame.pack(fill="x", pady=(0, 10))
            guard_var = tk.BooleanVar(value=appconfig.mass_delete_guard())
            grow = ttk.Frame(guard_frame); grow.pack(anchor="w", fill="x")
            ttk.Checkbutton(grow, text=_("Enable the mass-deletion guard"),
                            variable=guard_var).pack(side="left")
            help_btn(grow, "mass-delete-guard")
            gmin_row = ttk.Frame(guard_frame); gmin_row.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(gmin_row, text=_("Minimum items in one folder: ")).pack(side="left")
            gmin_var = tk.StringVar(value=str(appconfig.max_delete_min()))
            gmin_entry = ttk.Entry(gmin_row, textvariable=gmin_var, width=6)
            gmin_entry.pack(side="left")
            help_btn(gmin_row, "max-delete-min")
            gratio_row = ttk.Frame(guard_frame); gratio_row.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(gratio_row, text=_("Share of one folder (%): ")).pack(side="left")
            # Saisie en pour cent ; settings.json garde la fraction (0.5).
            gratio_shown = appconfig.max_delete_percent()
            gratio_var = tk.StringVar(value=str(gratio_shown))
            gratio_entry = ttk.Entry(gratio_row, textvariable=gratio_var, width=6)
            gratio_entry.pack(side="left")
            help_btn(gratio_row, "max-delete-ratio")

        # ---- Section Langue ----
        if _HAS_I18N:
            lang_frame = ttk.LabelFrame(frm, text=_("Interface language"), padding=10)
            lang_frame.pack(fill="x", pady=(0, 10))
            lang_var = tk.StringVar(value=i18n.read_language_setting())
            # Liste DÉROULANTE (au lieu de 7 boutons radio) : une seule rangée au
            # lieu de sept -> fenêtre Configuration nettement plus courte (utile en
            # basse résolution). `lang_var` continue de porter le CODE (auto/en/fr/…,
            # lu tel quel à l'enregistrement) ; le Combobox affiche des LIBELLÉS,
            # d'où la table de correspondance code <-> libellé.
            lang_choices = (("auto", _("Auto (system language)")),
                            ("en", "English"),
                            ("fr", "Français"),
                            ("de", "Deutsch"),
                            ("es", "Español"),
                            ("it", "Italiano"),
                            ("pt", "Português"))
            code_to_label = {c: lbl for c, lbl in lang_choices}
            label_to_code = {lbl: c for c, lbl in lang_choices}
            if lang_var.get() not in code_to_label:      # réglage inconnu -> auto
                lang_var.set("auto")
            lang_display = tk.StringVar(value=code_to_label[lang_var.get()])
            lang_combo = ttk.Combobox(
                lang_frame, textvariable=lang_display, state="readonly",
                values=[lbl for _c, lbl in lang_choices], width=26)
            lang_combo.pack(anchor="w")
            lang_combo.bind(
                "<<ComboboxSelected>>",
                lambda e: lang_var.set(label_to_code[lang_display.get()]))

        # ---- Section NAS ----
        if _HAS_CONFIG:
            nas_frame = ttk.LabelFrame(frm, text=_("NAS"), padding=10)
            nas_frame.pack(fill="x", pady=(0, 10))
            nas_var = tk.BooleanVar(value=appconfig.nas_enabled())
            nas_was_on = appconfig.nas_enabled()
            row1 = ttk.Frame(nas_frame); row1.pack(anchor="w", fill="x")
            ttk.Checkbutton(row1, text=_("Use a NAS"), variable=nas_var).pack(side="left")
            help_btn(row1, "nas-enabled")

            row2 = ttk.Frame(nas_frame); row2.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(row2, text=_("NAS mount point: ")).pack(side="left")
            mount_var = tk.StringVar(value=appconfig.nas_mount_path())
            mount_entry = ttk.Entry(row2, textvariable=mount_var, width=28)
            mount_entry.pack(side="left")
            help_btn(row2, "nas-mount-path")

            row2b = ttk.Frame(nas_frame); row2b.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(row2b, text=_("NAS identity (account name): ")).pack(side="left")
            ident_var = tk.StringVar(value=appconfig.account_name() or "")
            ident_entry = ttk.Entry(row2b, textvariable=ident_var, width=28)
            ident_entry.pack(side="left")
            help_btn(row2b, "nas-identity")

            row2c = ttk.Frame(nas_frame); row2c.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(row2c, text=_("NAS account running the watcher: ")).pack(side="left")
            svc_acct_var = tk.StringVar(value=appconfig.nas_service_account())
            svc_acct_entry = ttk.Entry(row2c, textvariable=svc_acct_var, width=20)
            svc_acct_entry.pack(side="left")
            help_btn(row2c, "nas-service-account")

            # ---- Tableau : correspondance des chemins de DONNÉES desktop<->NAS ----
            pm_head = ttk.Frame(nas_frame); pm_head.pack(anchor="w", fill="x", pady=(12, 0))
            ttk.Label(pm_head, text=_("NAS data-path correspondence:")).pack(side="left")
            help_btn(pm_head, "nas-path-map")

            # En-têtes ET lignes dans UNE SEULE grille.
            #
            # Auparavant les en-têtes vivaient dans leur propre cadre et les
            # lignes dans un autre : deux grilles indépendantes que Tk n'a
            # aucune raison d'aligner entre elles. Le titre « Vu sur le NAS »
            # se retrouvait au-dessus du bouton 📁 plutôt qu'au-dessus de son
            # champ, et le décalage n'apparaissait qu'une fois une
            # correspondance ajoutée — sans ligne, il n'y a rien à comparer.
            #
            # Une grille unique aligne les colonnes PAR CONSTRUCTION, quelle
            # que soit la largeur réelle des champs : plus rien à tenir en
            # phase à la main.
            pm_grid = ttk.Frame(nas_frame)
            pm_grid.pack(anchor="w", fill="x", pady=(2, 0))
            ttk.Label(pm_grid, text=_("Seen on this machine (desktop)"),
                      font=("", 8)).grid(row=0, column=0, sticky="w", padx=(0, 4))
            ttk.Label(pm_grid, text=_("Seen on the NAS"),
                      font=("", 8)).grid(row=0, column=2, sticky="w", padx=(0, 4))

            pm_rows = []   # liste de dicts {widgets, local_var, nas_var}
            pm_next_row = [1]   # rangée 0 = en-têtes ; les lignes suivent

            def pm_add_row(local="", nas=""):
                r = pm_next_row[0]
                pm_next_row[0] += 1
                cells = []   # widgets de CETTE rangée, pour la suppression
                lv = tk.StringVar(value=local)
                nv = tk.StringVar(value=nas)
                le = ttk.Entry(pm_grid, textvariable=lv, width=26)
                le.grid(row=r, column=0, padx=(0, 4), pady=2)
                cells.append(le)

                def browse_local(_v=lv):
                    d = pick_directory(dlg, title=_("Choose a data folder on this machine"))
                    if d:
                        _v.set(d)
                b_loc = ttk.Button(pm_grid, text="📁", width=3, command=browse_local)
                b_loc.grid(row=r, column=1, padx=(0, 6), pady=2)
                cells.append(b_loc)
                ne = ttk.Entry(pm_grid, textvariable=nv, width=24)
                ne.grid(row=r, column=2, padx=(0, 4), pady=2)
                cells.append(ne)

                # Point de statut coloré (gris = non testé, puis vert/jaune/rouge).
                # Pastille de statut dessinée (Canvas) : indépendante de la
                # police, la couleur est garantie (le glyphe ● n'était pas fiable
                # dans tous les environnements Tk). Gris = non testé.
                status = tk.Canvas(pm_grid, width=16, height=16, highlightthickness=0, bd=0)
                _dot_id = status.create_oval(3, 3, 13, 13, fill="#999999", outline="")
                status.grid(row=r, column=3, padx=(4, 2), pady=2)
                cells.append(status)
                status._dot_id = _dot_id

                def set_dot(color, _c=status):
                    """Peindre la pastille de statut (color = code hex)."""
                    try:
                        _c.itemconfigure(_c._dot_id, fill=color)
                    except Exception:
                        pass
                status._set_dot = set_dot

                last_msg = {"text": _("Not tested yet.")}

                # Infobulle : afficher le message du dernier test au survol/clic.
                def show_status_msg(_e=None):
                    dlg_info(dlg, last_msg["text"], title=_("Correspondence test"))
                status.bind("<Button-1>", show_status_msg)

                entry = {"cells": cells, "local_var": lv, "nas_var": nv,
                         "status": status, "last_msg": last_msg, "color": None}

                def run_test(_e=entry):
                    loc = _e["local_var"].get().strip()
                    na = _e["nas_var"].get().strip()
                    if not loc or not na:
                        dlg_info(dlg, _("Fill both the desktop path and the NAS path "
                                        "before testing."), title=_("Correspondence test"))
                        return
                    _e["status"]._set_dot("#3b82f6")  # bleu = en cours
                    # Le point de montage AFFICHÉ, même pas encore enregistré :
                    # c'est lui que l'utilisateur teste. Lu ICI, sur le fil
                    # principal — jamais une variable Tk dans le fil.
                    shown_mount = mount_var.get().strip() or None

                    def worker():
                        try:
                            color, msg = realtime_manager.run_selftest(
                                loc, na, nas_mount=shown_mount)
                        except Exception as ex:
                            color, msg = "yellow", _("Test error: {e}").format(e=ex)
                        def apply():
                            palette = {"green": "#22c55e", "yellow": "#eab308",
                                       "red": "#ef4444"}
                            _e["status"]._set_dot(palette.get(color, "#999999"))
                            _e["last_msg"]["text"] = msg
                            _e["color"] = color
                            # Mémoriser le verdict pour la paire EXACTE testée
                            # (consulté à l'ajout d'un mapping).
                            if _HAS_CONFIG:
                                try:
                                    appconfig.set_selftest_verdict(loc, na, color)
                                except Exception:
                                    pass
                        try:
                            self._ui(apply)
                        except Exception:
                            pass
                    import threading as _th
                    _th.Thread(target=worker, daemon=True).start()

                # Éditer un champ INVALIDE le verdict : point -> gris, verdict
                # mémorisé effacé (il ne correspondrait plus à la paire affichée).
                # On ne relance PAS le test (évite les tests en rafale à la frappe).
                def invalidate(*_a, _e=entry):
                    if _e["color"] is not None:
                        # Effacer l'ancien verdict (ancienne paire) si connu.
                        pass
                    _e["status"]._set_dot("#999999")
                    _e["last_msg"]["text"] = _("Not tested yet.")
                    _e["color"] = None
                lv.trace_add("write", invalidate)
                nv.trace_add("write", invalidate)

                b_test = ttk.Button(pm_grid, text=_("Test"), width=6, command=run_test)
                b_test.grid(row=r, column=4, padx=(2, 4), pady=2)
                cells.append(b_test)

                def remove_this(_e=entry):
                    # En grille PARTAGÉE, il n'y a plus de cadre par ligne à
                    # détruire : on retire chaque cellule de cette rangée. Les
                    # rangées suivantes gardent leur indice — Tk laisse
                    # simplement la rangée vide se refermer, l'alignement des
                    # colonnes n'en souffre pas.
                    for w in _e["cells"]:
                        try:
                            w.destroy()
                        except Exception:
                            pass
                    if _e in pm_rows:
                        pm_rows.remove(_e)
                b_del = ttk.Button(pm_grid, text="−", width=3, command=remove_this)
                b_del.grid(row=r, column=5, pady=2)
                cells.append(b_del)
                pm_rows.append(entry)
                return entry

            # Pré-remplir avec la table existante.
            for pair in appconfig.nas_path_map():
                e = pm_add_row(pair.get("local", ""), pair.get("nas", ""))
                # Restaurer le point coloré du dernier test mémorisé pour cette
                # paire EXACTE (le trace_add l'a mis au gris pendant le remplissage).
                if _HAS_CONFIG:
                    try:
                        c = appconfig.selftest_verdict(pair.get("local", ""),
                                                       pair.get("nas", ""))
                    except Exception:
                        c = None
                    if c:
                        palette = {"green": "#22c55e", "yellow": "#eab308",
                                   "red": "#ef4444"}
                        e["status"]._set_dot(palette.get(c, "#999999"))
                        e["color"] = c
                        # Restaurer aussi un message cohérent avec la couleur
                        # (seule la couleur est mémorisée ; on reconstruit un
                        # libellé d'état. Re-tester donne le détail complet frais).
                        restored = {
                            "green": _("Last test: OK (paths match and the "
                                       "real-time chain works). Re-test for a "
                                       "fresh check."),
                            "yellow": _("Last test: a problem was reported. "
                                        "Re-test for details."),
                            "red": _("Last test: paths did not match. "
                                     "Re-test for details."),
                        }.get(c)
                        if restored:
                            e["last_msg"]["text"] = restored

            pm_btns = ttk.Frame(nas_frame); pm_btns.pack(anchor="w", fill="x", pady=(2, 0))
            ttk.Button(pm_btns, text=_("+ Add a correspondence"),
                       command=lambda: pm_add_row()).pack(side="left")

            def test_all():
                for e in pm_rows:
                    # Déclenche le test de chaque ligne remplie (chacun dans son thread).
                    if e["local_var"].get().strip() and e["nas_var"].get().strip():
                        for w in e["cells"]:
                            if isinstance(w, ttk.Button) and w.cget("text") == _("Test"):
                                w.invoke()
                                break
            ttk.Button(pm_btns, text=_("Test all"),
                       command=test_all).pack(side="left", padx=(6, 0))

            # Légende des couleurs (cliquer un point donne le détail).
            ttk.Label(nas_frame, font=("", 8), foreground="#666666",
                      text=_("Test: ● green = works · ● yellow = issue · "
                             "● red = paths don't match · click a dot for details")
                      ).pack(anchor="w", pady=(2, 0))

            def _set_children_state(container, state):
                """Active/désactive récursivement les contrôles d'un conteneur.
                Récursif (et non une liste tenue à la main) pour que les lignes
                AJOUTÉES APRÈS COUP suivent automatiquement l'état. Les Canvas
                (pastilles de statut) sont laissés intacts : purement informatifs,
                leur rendu ne doit pas changer."""
                for child in container.winfo_children():
                    if not isinstance(child, tk.Canvas):
                        try:
                            child.configure(state=state)
                        except tk.TclError:
                            pass          # conteneur sans option « state »
                    _set_children_state(child, state)

            def sync_mount_state(*_a):
                state = "normal" if nas_var.get() else "disabled"
                mount_entry.configure(state=state)
                ident_entry.configure(state=state)
                svc_acct_entry.configure(state=state)
                # Le tableau de correspondance suit le même sort que le reste des
                # réglages NAS : sans NAS il n'a aucun sens, or il restait actif
                # (incohérence). Le bouton d'aide « ? » de l'en-tête reste, lui,
                # accessible pour pouvoir lire l'explication.
                for container in (pm_grid, pm_btns):
                    _set_children_state(container, state)
            nas_var.trace_add("write", sync_mount_state)
            sync_mount_state()

            # ---- Section Extensions ----
            ext_frame = ttk.LabelFrame(frm, text=_("File extensions"), padding=10)
            ext_frame.pack(fill="x", pady=(0, 10))
            rename_var = tk.BooleanVar(value=appconfig.rename_ext_enabled())
            row3 = ttk.Frame(ext_frame); row3.pack(anchor="w", fill="x")
            ttk.Checkbutton(row3, text=_("Fix uppercase extensions"),
                            variable=rename_var).pack(side="left")
            help_btn(row3, "rename-ext-enabled")

            row4 = ttk.Frame(ext_frame); row4.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(row4, text=_("Suffix on name clash: ")).pack(side="left")
            suffix_var = tk.StringVar(value=appconfig.rename_ext_collision_suffix())
            suffix_entry = ttk.Entry(row4, textvariable=suffix_var, width=20)
            suffix_entry.pack(side="left")
            help_btn(row4, "rename-ext-suffix")

            row5 = ttk.Frame(ext_frame); row5.pack(anchor="w", fill="x", pady=(8, 0))
            ttk.Label(row5, text=_("Only these extensions: ")).pack(side="left")
            wl_var = tk.StringVar(value=appconfig.format_ext_list())
            wl_entry = ttk.Entry(row5, textvariable=wl_var, width=40)
            wl_entry.pack(side="left", fill="x", expand=True)
            help_btn(row5, "rename-ext-whitelist")

            def sync_suffix_state(*_a):
                state = "normal" if rename_var.get() else "disabled"
                suffix_entry.configure(state=state)
                wl_entry.configure(state=state)
            rename_var.trace_add("write", sync_suffix_state)
            sync_suffix_state()

            # ---- Section Barre des tâches ----
            tray_frame = ttk.LabelFrame(frm, text=_("System tray"), padding=10)
            tray_frame.pack(fill="x", pady=(0, 10))
            tray_var = tk.BooleanVar(value=appconfig.tray_enabled())
            row5 = ttk.Frame(tray_frame); row5.pack(anchor="w", fill="x")
            ttk.Checkbutton(row5, text=_("Show the status icon in the system tray"),
                            variable=tray_var).pack(side="left")
            help_btn(row5, "tray-icon")

            # ---- Section Lanceur d'application ----
            launcher_frame = ttk.LabelFrame(frm, text=_("Application launcher"), padding=10)
            launcher_frame.pack(fill="x", pady=(0, 10))
            launcher_menu_var = tk.BooleanVar(
                value=os.path.exists(self._launcher_menu_path()))
            launcher_desk_var = tk.BooleanVar(
                value=os.path.exists(self._launcher_desktop_path()))
            row6 = ttk.Frame(launcher_frame); row6.pack(anchor="w", fill="x")
            ttk.Checkbutton(row6, text=_("Show in the applications menu"),
                            variable=launcher_menu_var).pack(side="left")
            # Où le retrouver : le .desktop déclare « Categories=Network », que la
            # plupart des bureaux (Cinnamon, MATE, XFCE, KDE) rangent dans la
            # section « Internet ». Formulé avec « généralement » à dessein : le
            # nom exact dépend du bureau et de sa langue, et certains (GNOME
            # moderne) n'ont pas de sous-menus par catégorie du tout.
            ttk.Label(launcher_frame, font=("", 8), foreground="#666666",
                      text=_("Usually appears in the “Internet” section of the menu.")
                      ).pack(anchor="w", padx=(20, 0))
            row6b = ttk.Frame(launcher_frame); row6b.pack(anchor="w", fill="x")
            ttk.Checkbutton(row6b, text=_("Create a desktop shortcut"),
                            variable=launcher_desk_var).pack(side="left")
            help_btn(row6b, "launcher-desktop")
            # Cible : aucun fichier / mapping courant (courant seulement si un
            # fichier est ouvert). Pré-réglé selon un lanceur existant, pour que
            # ré-enregistrer soit idempotent.
            row6c = ttk.Frame(launcher_frame); row6c.pack(anchor="w", fill="x", pady=(4, 0))
            ttk.Label(row6c, text=_("The launcher opens:")).pack(side="left")
            launcher_target_var = tk.StringVar(
                value=("current" if (self._launcher_existing_target()
                                     and self.config_path) else "none"))
            ttk.Radiobutton(row6c, text=_("no file"), value="none",
                            variable=launcher_target_var).pack(side="left", padx=(6, 0))
            _cur_rb = ttk.Radiobutton(row6c, text=_("the current mapping"),
                                      value="current", variable=launcher_target_var)
            _cur_rb.pack(side="left", padx=(6, 0))
            if not self.config_path:
                _cur_rb.configure(state="disabled")
                launcher_target_var.set("none")

        def _offer_nas_wizard():
            # NAS activé ici sur un compte qui ne l'avait pas : PROPOSER les
            # pages du NAS de l'assistant (rien ne s'ouvre sans le demander).
            if (setup_wizard is not None and _HAS_REALTIME and not nas_was_on
                    and nas_var.get()):
                if dlg_confirm(self, _(
                        "You turned the NAS on. The setup assistant can guide "
                        "you through the NAS steps: shared folder, data folders "
                        "and the watcher on the NAS.\n\nOpen it now?"),
                        title=_("Setup assistant"), ok_text=_("Open it"),
                        cancel_text=_("Not now")):
                    self.on_setup_wizard(start="nas")

        def _finish(old_ident):
            # Continuation d'apply() APRÈS la décision de migration NAS. Séparée
            # pour que les renommages NFS de la migration puissent tourner dans un
            # worker sans figer le GUI : appelée soit directement (pas de
            # migration), soit depuis le callback self._ui une fois la migration
            # faite. N'exécute que des écritures LOCALES + un éventuel redémarrage
            # des démons (systemctl), rien de bloquant sur NFS.
            if _HAS_CONFIG:
                appconfig.set_account_name(ident_var.get())
                appconfig.set_rename_ext_enabled(rename_var.get())
                appconfig.set_rename_ext_collision_suffix(suffix_var.get())
                # Liste blanche : une saisie vide est LÉGITIME (= ne rien
                # restreindre), elle doit donc être enregistrée telle quelle.
                appconfig.set_rename_ext_whitelist(wl_var.get())
                # Disjoncteur : une saisie illisible est ignorée en silence
                # plutôt que d'écraser un réglage valide par une valeur fausse.
                appconfig.set_cli_stall_minutes(stall_var.get())
                appconfig.set_cli_stall_max_kills(kills_var.get())
                appconfig.set_create_thumbnails(thumb_var.get())
                # Garde-fou de masse : seuils déjà validés dans apply().
                appconfig.set_mass_delete_guard(guard_var.get())
                appconfig.set_max_delete_min(gmin_var.get())
                # Pour cent : n'écrit que si la valeur affichée a changé, pour ne
                # pas arrondir une fraction fine (0.333) à un simple « OK ».
                if appconfig.parse_percent(gratio_var.get()) != gratio_shown:
                    appconfig.set_max_delete_percent(gratio_var.get())
                # Icône de barre des tâches : effet IMMÉDIAT (démarrage à
                # l'activation ; extinction d'elle-même à la désactivation).
                appconfig.set_tray_enabled(tray_var.get())
                self._apply_tray_setting(tray_var.get())
                self._apply_launcher_setting(
                    launcher_menu_var.get(), launcher_desk_var.get(),
                    self.config_path if launcher_target_var.get() == "current"
                    else None)

            # Redémarrage AUTOMATIQUE des démons SEULEMENT si un réglage FIGÉ a
            # changé. Analyse du code : le seul réglage lu au DÉMARRAGE du consumer
            # (hors boucle) est l'identité (account_name → _user_from_config). Tous
            # les autres réglages pertinents sont relus dynamiquement à chaque
            # cycle (nas_enabled, nas_mount_path) ou à chaque passage du moteur
            # (rename_ext_*), donc ils s'appliquent seuls — aucun redémarrage requis.
            # On redémarre donc silencieusement uniquement quand l'identité change.
            identity_changed = bool(
                _HAS_CONFIG and _HAS_REALTIME
                # account_name() peut valoir None (identité jamais définie) : le
                # normaliser en "" pour ne pas déclencher un redémarrage parasite
                # des démons quand l'identité était None ET le champ vide
                # (None != "" était vrai à tort).
                and (old_ident or "") != (ident_var.get() or "").strip())
            # restart_daemons() renvoie (ok, message) et NE LÈVE PAS en cas
            # d'échec (systemctl en erreur -> ok=False). L'ancien code posait
            # restarted=True sans regarder ok : le GUI annonçait « démons
            # redémarrés » même en échec, alors que le consommateur continuait avec
            # l'ANCIENNE identité NAS (billets déposés sous l'ancien nom). On teste
            # donc ok, et en cas d'échec on affiche le message localisé renvoyé par
            # realtime_manager (aucune chaîne neuve à traduire).
            restarted = False
            restart_msg = ""
            if identity_changed:
                try:
                    _ok_r, restart_msg = realtime_manager.restart_daemons()
                    restarted = bool(_ok_r)
                except Exception as _e:
                    restarted = False
                    restart_msg = str(_e)

            dlg.destroy()
            if restarted:
                dlg_info(self, _("Configuration saved.\n\nThe background daemons "
                        "were restarted to apply the new NAS identity."),
                        title=_("Configuration"))
            elif identity_changed:
                # Identité changée mais redémarrage ÉCHOUÉ : ne pas prétendre au
                # succès. Le message localisé de realtime_manager dit ce qui a
                # échoué ; les démons tournent encore avec l'ancienne identité.
                dlg_error(self, restart_msg or _("Configuration"),
                          title=_("Configuration"))
            else:
                dlg_info(self, _("Configuration saved.\n\nChanges apply "
                        "automatically (the window uses them at its next launch)."),
                        title=_("Configuration"))
            if _HAS_CONFIG:
                _offer_nas_wizard()

        def _after_migrate(mok, mmsg, old_ident):
            # Reprise après la migration NAS asynchrone (sur le fil principal, via
            # self._ui). Réactive OK, affiche le verdict, reprend le grab, puis
            # poursuit la continuation — sauf si la migration a échoué (réglage
            # inchangé : l'utilisateur re-choisit).
            if not dlg.winfo_exists():
                return
            try:
                ok_btn.configure(state="normal")
            except tk.TclError:
                pass
            (dlg_info if mok else dlg_error)(dlg, mmsg, title=_("NAS identity"))
            dlg.grab_set()
            if not mok:
                return       # réglage inchangé : re-choisir
            _finish(old_ident)

        def apply():
            old_ident = None
            if _HAS_CONFIG:
                ok, reason = appconfig.validate_collision_suffix(suffix_var.get())
                if not ok:
                    dlg_error(dlg, reason, title=_("Configuration"))
                    dlg.grab_set()
                    return
                # Un point de montage NAS vide est rejeté EN SILENCE par
                # config.set_nas_mount_path (retour False, ancienne valeur
                # conservée). On le surface AVANT toute écriture — comme la
                # validation du suffixe — sinon l'utilisateur croit avoir vidé le
                # champ alors que rien n'a changé. Uniquement pertinent quand un
                # NAS est activé (sinon le champ est grisé et sa valeur ignorée).
                if nas_var.get() and not mount_var.get().strip():
                    dlg_error(dlg, _("The NAS mount point cannot be empty when a "
                                     "NAS is enabled."), title=_("Configuration"))
                    dlg.grab_set()
                    return
                _acct = svc_acct_var.get().strip()
                if _acct and not appconfig.valid_account_name(_acct):
                    dlg_error(dlg, _("“{a}” is not a valid account name: use "
                                     "letters, digits, “.”, “_” or “-”, starting "
                                     "with a letter.").format(a=_acct),
                              title=_("Configuration"))
                    dlg.grab_set()
                    svc_acct_entry.focus_set()
                    return
                # Seuils du garde-fou : une valeur refusée ne serait pas écrite
                # (l'ancienne resterait), donc on le dit avant d'enregistrer.
                if appconfig.parse_min(gmin_var.get()) is None:
                    dlg_warning(dlg, _("The minimum must be a whole number, 0 or more."),
                                title=_("Invalid threshold"))
                    dlg.grab_set()
                    gmin_entry.focus_set()
                    return
                if appconfig.parse_percent(gratio_var.get()) is None:
                    dlg_warning(dlg, _("The share must be a whole number "
                                       "from 0 to 100."),
                                title=_("Invalid threshold"))
                    dlg.grab_set()
                    gratio_entry.focus_set()
                    return
            # Chemin du CLI : valider ICI, au moment où on le saisit, plutôt
            # qu'au prochain démarrage. Signaler l'erreur une fenêtre plus tard
            # oblige à revenir sur ses pas, et les symptômes intermédiaires
            # (version indéterminable, capacités liées à la version retombant
            # sur leur repli) masquent la vraie cause.
            #
            # On AVERTIT sans bloquer : le binaire peut n'être pas encore
            # téléchargé au moment où l'on prépare la configuration. Deux
            # points de sortie, comme partout ailleurs — corriger ou assumer.
            _cli_saisi = (cli_var.get() or "").strip()
            if _HAS_CONFIG and _cli_saisi and not appconfig.cli_is_usable(_cli_saisi):
                _msg = "\n".join(appconfig.cli_unusable_explanation(_cli_saisi))
                if not dlg_confirm(dlg, _msg + "\n\n" + _(
                        "Save this path anyway?"),
                        title=_("Proton CLI unusable"), kind="warning",
                        ok_text=_("Save anyway"), cancel_text=_("Fix the path")):
                    dlg.grab_set()
                    cli_entry.focus_set()
                    return

            if _HAS_I18N:
                i18n.write_language_setting(lang_var.get())
            if _HAS_CONFIG:
                # 1.25.3 — on retient le chemin AVANT d'enregistrer, pour savoir
                # s'il a réellement changé (voir la re-sonde plus bas).
                _ancien_cli = appconfig.resolve_proton_cli()
                appconfig.set_proton_cli_path(_cli_saisi or None)
                appconfig.set_nas_enabled(nas_var.get())
                appconfig.set_nas_mount_path(mount_var.get())
                appconfig.set_nas_service_account(svc_acct_var.get())
                if _HAS_REALTIME:
                    # Les chemins du NAS suivent le point de montage enregistré
                    # sans relancer l'application.
                    realtime_manager.refresh_nas_paths()
                # Table de correspondance des chemins de données (lignes non vides).
                pairs = [{"local": e["local_var"].get().strip(),
                          "nas": e["nas_var"].get().strip()}
                         for e in pm_rows
                         if e["local_var"].get().strip() and e["nas_var"].get().strip()]
                appconfig.set_nas_path_map(pairs)
                # 1.25.3 — Le binaire a changé : rafraîchir le TABLEAU, pour
                # que la colonne des révisions (↺ / ⚠) dise la vérité tout de
                # suite. Avec le cache de version désormais porté par l'empreinte
                # du binaire (proton_sync 1.9.3), elle est recalculée sur le
                # NOUVEAU binaire.
                #
                # On ne RÉ-ANNONCE rien ici, délibérément, pour deux raisons :
                #   • la fenêtre Configuration est encore ouverte à cet instant —
                #     un dialogue lancé d'ici s'empilerait par-dessus elle ;
                #   • l'avis sur les révisions appartient au CHARGEMENT d'un
                #     fichier de mappings (« une fois par chargement », voir sa
                #     docstring) : c'est ce qui lui garde son pouvoir d'alerte.
                #     Il reparaîtra au prochain chargement, avec la bonne
                #     version.
                # Conditionné à un VRAI changement : sinon chaque enregistrement
                # de la configuration redessinerait le tableau pour rien.
                if appconfig.resolve_proton_cli() != _ancien_cli:
                    self._refresh_tree()
                # MIGRATION C : si l'identité change et que l'ancienne existe sur le
                # NAS, proposer le renommage (file + copie de mappings, billets
                # préservés). Les renommages NFS partent dans un WORKER pour ne pas
                # figer le GUI (la sonde nas_reachable ci-dessous borne déjà le
                # serveur muet ; le worker couvre l'I/O qui bloque après une sonde
                # réussie). La continuation reprend dans _after_migrate. Refusée ou
                # non applicable -> le réglage change quand même ; l'ancien reste sur
                # le NAS (le watcher le signalera comme orphelin s'il a des billets).
                old_ident = appconfig.account_name()
                new_ident = (ident_var.get() or "").strip()
                if (_HAS_REALTIME and old_ident and new_ident
                        and old_ident != new_ident
                        and nas_var.get()
                        and realtime_manager.nas_reachable()
                        and (os.path.isdir(os.path.join(
                                realtime_manager.NAS_QUEUE_DIR, old_ident))
                             or os.path.exists(os.path.join(
                                realtime_manager.NAS_CONFIG_DIR,
                                f"mappings-{old_ident}.json")))):
                    if dlg_confirm(dlg,
                            _("The identity “{a}” exists on the NAS (marker "
                              "queue and/or mappings copy).\n\nMigrate it to "
                              "“{b}”? Everything is simply renamed — pending "
                              "markers and continuity are preserved.").format(
                              a=old_ident, b=new_ident),
                            title=_("NAS identity"),
                            ok_text=_("Migrate"),
                            cancel_text=_("Do not migrate")):
                        try:
                            ok_btn.configure(state="disabled")
                        except tk.TclError:
                            pass

                        def work(_old=old_ident, _new=new_ident):
                            mok, mmsg = realtime_manager.migrate_nas_identity(
                                _old, _new)
                            self._ui(lambda: _after_migrate(mok, mmsg, _old))
                        threading.Thread(target=work, daemon=True).start()
                        return    # la suite reprend dans _after_migrate
                    dlg.grab_set()
            _finish(old_ident)

        ttk.Button(btns, text=_("Cancel"),
                   command=dlg.destroy).pack(side="right", padx=4)
        ok_btn = ttk.Button(btns, text=_("OK"), command=apply)
        ok_btn.pack(side="right")

        # Dimensionnement résolution-conscient : largeur = contenu + scrollbar ;
        # hauteur plafonnée à ~90 % de l'écran (au-delà, le contenu défile), pour
        # que les boutons restent visibles même en basse résolution.
        dlg.update_idletasks()
        _w = frm.winfo_reqwidth() + _vsb.winfo_reqwidth() + 6
        _h = min(frm.winfo_reqheight() + btns.winfo_reqheight() + 6,
                 int(dlg.winfo_screenheight() * 0.9))
        # Position posée EN MÊME TEMPS que la taille (centrée horizontalement sur
        # la fenêtre parente, un peu au-dessus du centre vertical) : sinon le
        # gestionnaire de fenêtres place la fenêtre lui-même, et le
        # redimensionnement la fait bouger. Bornée à l'écran pour ne pas déborder.
        _x = self.winfo_rootx() + max(0, (self.winfo_width() - _w) // 2)
        _y = self.winfo_rooty() + max(0, (self.winfo_height() - _h) // 3)
        _x = max(0, min(_x, dlg.winfo_screenwidth() - _w))
        _y = max(0, min(_y, dlg.winfo_screenheight() - _h))
        dlg.geometry(f"{_w}x{_h}+{_x}+{_y}")
        # Affichage UNIQUE, déjà à la bonne taille et au bon endroit.
        dlg.deiconify()
        dlg.grab_set()



    # ---------- Lancement de la synchro ----------
    def _current_selection_sources(self):
        """Sources des mappings actuellement sélectionnés dans l'arbre.
        Retourne None si aucune ligne n'est sélectionnée (=> passage sur TOUS les
        mappings), sinon la liste des 'source' sélectionnées (=> --only-source
        ciblé). Le tableau autorise la multi-sélection, exactement comme
        l'amorçage : « Lancer la synchro » et « Amorcer » suivent la même règle."""
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            chosen = [self.mappings[int(iid)] for iid in sel]
        except (ValueError, IndexError):
            return None
        srcs = [m["source"] for m in chosen if m.get("source")]
        return srcs or None

    def _mappings_for_sources(self, only_sources):
        """Sous-ensemble de mappings correspondant à only_sources (comparaison de
        chemins normalisée, comme le moteur). Si only_sources est None, renvoie
        tous les mappings. Sert à cadrer l'avertissement de suppression sur la
        portée réelle du passage."""
        if not only_sources:
            return list(self.mappings)
        wanted = {os.path.normpath(s) for s in only_sources}
        return [m for m in self.mappings
                if os.path.normpath(m.get("source", "")) in wanted]

    def _build_engine_args(self, only_sources=None):
        """Construit la liste d'arguments du moteur selon les options cochées.
        Si only_sources est fourni (sélection dans l'arbre), restreint le passage
        à ces mappings via --only-source (répétable) — même mécanisme que
        l'amorçage. Sans sélection : tous les mappings sont traités."""
        args = [self.config_path]
        if self.opt_dry_run.get():
            args.append("--dry-run")
        if self.opt_verify_hash.get():
            args.append("--verify-hash")
        if self.opt_ignore_cache.get():
            args.append("--ignore-cache")
        if self.opt_verbose.get():
            args.append("-v")
        if self.opt_delete.get():
            args.append("--delete")
        for s in (only_sources or []):
            args += ["--only-source", s]
        return args

    def _log_path(self):
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M")
        return os.path.join(DEFAULT_LOG_DIR, f"sync-{ts}.log")

    def _build_shell_command(self, only_sources=None):
        """Reconstruit une commande shell équivalente, copiable dans un terminal.
        Reflète la sélection courante (only_sources) pour rester fidèle à ce que
        « Lancer la synchro » exécuterait."""
        engine_args = self._build_engine_args(only_sources)
        log_path = self._log_path()
        cmd = (
            f"PROTON_DRIVE_CLI={shlex.quote(cli_path())} "
            f"python3 {shlex.quote(DEFAULT_ENGINE)} "
            + " ".join(shlex.quote(a) for a in engine_args)
            + f" 2>&1 | tee {shlex.quote(log_path)}"
        )
        return cmd

    def on_copy_command(self):
        if not self.config_path:
            dlg_info(self, _("Open or save a mappings file first."), title=_("No file"))
            return
        cmd = self._build_shell_command(self._current_selection_sources())
        self.clipboard_clear()
        self.clipboard_append(cmd)
        self.status.set(_("Command copied to the clipboard."))
        self._append_output(_("[Command copied]") + "\n" + cmd + "\n\n")

    def on_clear_output(self):
        self._drain_output_queue()
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")

    def _drain_output_queue(self):
        """Vide la file de sortie sans l'afficher (avant un effacement / re-filtrage)."""
        q = getattr(self, "_out_queue", None)
        if q is None:
            return
        try:
            while True:
                q.get_nowait()
        except queue.Empty:
            pass

    def _append_output(self, text):
        """Producteur : file la ligne dans une queue thread-safe. Le rendu réel est
        fait par _pump_output (thread principal, par lots). Sûr depuis n'importe
        quel thread — aucun appel Tkinter inter-thread."""
        q = getattr(self, "_out_queue", None)
        if q is None:
            self._out_queue = q = queue.Queue()
        q.put(text)

    # Cap anti-gonflement du widget de sortie : au-delà de _OUTPUT_MAX_LINES, on
    # rogne les plus anciennes lignes (le log DISQUE reste la référence complète).
    # Garde le widget réactif sur les très gros passages.
    _OUTPUT_MAX_LINES = 8000
    _OUTPUT_TRIM_TO = 6000

    def _pump_output(self):
        """Consommateur (thread principal) : vide la file par LOTS — une seule
        insertion et un seul autoscroll pour tout ce qui s'est accumulé depuis le
        dernier passage. Se reprogramme toujours."""
        chunks = []
        try:
            while True:
                chunks.append(self._out_queue.get_nowait())
        except queue.Empty:
            pass
        if chunks:
            try:
                self.output.configure(state="normal")
                self.output.insert("end", "".join(chunks))
                total = int(self.output.index("end-1c").split(".")[0])
                if total > self._OUTPUT_MAX_LINES:
                    self.output.delete("1.0", f"{total - self._OUTPUT_TRIM_TO}.0")
                self.output.see("end")
                self.output.configure(state="disabled")
            except Exception:
                pass
        self.after(80, self._pump_output)

    # ---------- Affichage épuré (un chemin par dossier) vs brut (« Détaillé ») ----------
    _STATUS_PREFIXES = _EDITOR_STATUS_PREFIXES

    def _is_status_line(self, stripped):
        """Ligne d'orchestration / de résumé / d'erreur : toujours affichée, même en
        mode épuré (pour ne jamais perdre le fil ni masquer une erreur)."""
        return line_is_status(stripped)

    def _is_error_line(self, stripped):
        """Ligne d'erreur ou d'avertissement (pour le filtre « ❗ Erreurs seules »)."""
        return line_is_error(stripped)

    def _render_line(self, line):
        """Décide de l'affichage d'UNE ligne selon les filtres courants.

        [run-result] n'est jamais affiché (il reste dans le journal). Le résumé,
        ligne juste avant, est retenu jusqu'à ce JSON : la vue par défaut et
        « erreurs seules » ne le montrent que si un compteur d'échec est non nul.
        Le compteur de dossiers est mis à jour avant tout filtre."""
        if line.lstrip().startswith("📂"):
            self._folders_shown = getattr(self, "_folders_shown", 0) + 1
        pending, shown = editor_output_step(
            getattr(self, "_output_pending", None), line,
            self._verbose_flag, self._errors_only_flag)
        self._output_pending = pending
        for item in shown:
            self._append_output(item if item.endswith("\n") else item + "\n")

    def _flush_pending_output(self):
        """Affiche la ligne retenue en fin de flux, avec le filtre ordinaire.

        Le résumé suivi de [run-result] a déjà été tranché. Ce qui reste est une
        ligne ordinaire (le flux s'est arrêté dessus)."""
        pending = getattr(self, "_output_pending", None)
        self._output_pending = None
        if pending is None:
            return
        if _ordinary_visible(pending, self._verbose_flag, self._errors_only_flag):
            self._append_output(pending if pending.endswith("\n") else pending + "\n")

    def _feed_output(self, line):
        """Affiche une ligne du moteur selon le filtre courant, et la bufferise via
        le log disque (le vrai flux complet). L'appelant écrit toujours la ligne
        entière dans le log disque, quel que soit le filtre d'affichage.

        Les lignes de progression (préfixe @@PROGRESS) sont INTERCEPTÉES ici :
        elles alimentent la barre de progression et ne sont JAMAIS écrites au
        journal (sinon elles pollueraient le flux)."""
        if line.lstrip().startswith("@@PROGRESS"):
            self._handle_progress_line(line.strip())
            return
        if line.startswith("@@DELETE-GUARD"):
            return
        self._render_line(line)

    def _handle_progress_line(self, line):
        """Parse une ligne @@PROGRESS et met à jour l'indicateur d'envoi (dans le
        thread GUI via after). Format : @@PROGRESS k=v k=v … . Parsing DÉFENSIF :
        un champ manquant ou un format inattendu ne casse rien (ligne ignorée).

        Seuls state=start (afficher « Envoi en cours — N fichiers, X Go ») et
        state=done (masquer) sont traités."""
        fields = {}
        try:
            for tok in line.split()[1:]:            # sauter « @@PROGRESS »
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    fields[k] = v
        except Exception:
            return
        state = fields.get("state")
        if state == "start":
            files = fields.get("files", "?")
            try:
                gb = int(fields.get("bytes", "0")) / (1024 ** 3)
                size_txt = _("{gb:.2f} GB").format(gb=gb) if gb >= 0.01 else _("< 0.01 GB")
            except Exception:
                size_txt = "?"
            txt = _("Uploading — {n} file(s), {size}").format(n=files, size=size_txt)
            self._ui(lambda: self._show_progress(txt))
        elif state == "done":
            self._ui(self._hide_progress)

    def _show_progress(self, text):
        """Affiche l'indicateur d'envoi discret (texte seul, pas de barre animée)."""
        try:
            self.progress_label.configure(text="⬆ " + text)
            if not self._progress_active:
                self.progress_frame.pack(side="top", fill="x", pady=(4, 0))
                self._progress_active = True
        except Exception:
            pass

    def _hide_progress(self):
        """Masque l'indicateur d'envoi (fin d'un envoi)."""
        try:
            if self._progress_active:
                self.progress_frame.pack_forget()
                self._progress_active = False
        except Exception:
            pass

    def _reapply_output_filter(self):
        """Re-filtre l'affichage quand on (dé)coche « Erreurs seules » : on efface
        la zone et on rejoue le log disque du passage courant (source complète) à
        travers le filtre courant. Ainsi cocher la case révèle les erreurs déjà
        passées, pas seulement les lignes à venir. Sans log courant : no-op."""
        path = getattr(self, "_current_log_path", None)
        self._drain_output_queue()
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")
        self._last_shown_folder = None
        self._output_pending = None
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    self._render_line(line)
        except OSError:
            pass
        self._flush_pending_output()

    def on_run_sync(self):
        if not self.config_path:
            dlg_info(self, _("Open or save a mappings file first."), title=_("No file"))
            return
        # Portée du passage = sélection VIVANTE, capturée AVANT tout enregistrement.
        # Un enregistrement rafraîchit l'arbre (tree.delete des enfants) et
        # effacerait la sélection : on la lit donc en premier, comme l'amorçage.
        # None => tous les mappings ; sinon => --only-source ciblé (D1).
        only_sources = self._current_selection_sources()
        if self.dirty:
            if dlg_confirm(self,
                           _("The mappings file has unsaved changes. "
                           "Save them before running?"),
                           title=_("Save first?"), kind="question",
                           ok_text=_("Save"), cancel_text=_("No")):
                self.on_save()
        if self.sync_process and self.sync_process.poll() is None:
            dlg_info(self, _("A sync is already running."), title=_("Already running"))
            return
        if not os.path.exists(DEFAULT_ENGINE):
            dlg_error(self, _("The engine was not found at:\n{p}").format(p=DEFAULT_ENGINE),
                      title=_("Engine not found"))
            return

        # Mappings réellement concernés par ce passage (portée) : la sélection
        # restreint aussi l'avertissement de suppression, pour qu'il ne parle que
        # des mappings qui seront effectivement traités.
        eff_mappings = self._mappings_for_sources(only_sources)
        # Réutilise les chaînes de portée déjà présentes au catalogue (amorçage).
        scope_txt = (_("{n} selected mapping(s)").format(n=len(only_sources))
                     if only_sources
                     else _("all {n} mapping(s)").format(n=len(self.mappings)))
        scope_line = _("Scope: {s}").format(s=scope_txt)
        if only_sources:
            scope_line += "\n  • " + "\n  • ".join(
                os.path.basename(s) for s in only_sources)

        # Confirmation de sécurité si la propagation des suppressions est active
        # en mode RÉEL (le dry-run ne supprime rien, donc pas de confirmation).
        if self.opt_delete.get() and not self.opt_dry_run.get():
            # Plus de mode « définitif » honoré (le CLI ne le permet plus) : un
            # ancien mapping réglé ainsi va à la corbeille comme les autres, et
            # l'avertissement « IRRÉVERSIBLE » qui le distinguait a été retiré.
            any_delete = any(m.get("allow_delete") for m in eff_mappings)
            if not any_delete:
                msg = (scope_line + "\n\n" +
                       _("“Propagate deletions” is checked, but no mapping in scope "
                       "allows deletion (set it via Edit). Nothing will be "
                       "deleted.\n\nRun anyway?"))
                kind = "info"
            else:
                msg = (scope_line + "\n\n" +
                       _("You are launching a sync with “Propagate deletions”.\n\n"
                       "For the mappings that allow deletion, what was deleted "
                       "locally will be sent to the Proton trash. For two-way "
                       "mappings, what was deleted on Proton is also deleted "
                       "here; its version stays in the Proton trash. Everything "
                       "is recoverable until you empty the trash, which never "
                       "empties itself.\n\n"
                       "Tip: a “Test (dry-run)” first shows what would be "
                       "deleted.\n\nRun?"))
                kind = "question"
            if not dlg_confirm(self, msg, title=_("Confirm deletion propagation"),
                               kind=kind, ok_text=_("Run"), cancel_text=_("Cancel")):
                self.status.set(_("Launch cancelled."))
                return

        os.makedirs(DEFAULT_LOG_DIR, exist_ok=True)
        log_path = self._log_path()
        self._current_log_path = log_path
        engine_args = self._build_engine_args(only_sources)
        cmd = ["python3", DEFAULT_ENGINE] + engine_args

        env = dict(os.environ)
        env["PROTON_DRIVE_CLI"] = cli_path()

        # Bannière de portée (D2 = option a) : bien visible, sans modale pour un
        # passage additif. Sélection => sous-ensemble ; aucune => tous. Réutilise
        # scope_line (chaînes déjà au catalogue) pour éviter de nouveaux msgid.
        self._append_output("▶ " + scope_line + "\n")
        self._append_output(_("=== Launch: {c} ===").format(c=" ".join(shlex.quote(c) for c in cmd)) + "\n")
        self._append_output(_("=== Log: {p} ===").format(p=log_path) + "\n\n")
        self.status.set(_("Sync in progress…")
                        + ((" — " + scope_txt) if only_sources else ""))
        self.run_button.configure(state="disabled")
        self.stop_button.configure(state="normal")

        # Lancer dans un thread pour ne pas figer l'interface.
        t = threading.Thread(target=self._run_sync_thread, args=(cmd, env, log_path), daemon=True)
        t.start()

    def _run_sync_thread(self, cmd, env, log_path, offer_mass_delete=True):
        # offer_mass_delete : une seule offre. La relance avec
        # --allow-mass-delete-in passe False, donc un second [delete-guard]
        # ne rouvre pas le dialogue.
        refused = []                     # (dossier, n, t) lus sur @@DELETE-GUARD
        try:
            with open(log_path, "w", encoding="utf-8") as logf:
                self.sync_process = subprocess.Popen(
                    cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1,  # line-buffered
                )
                self._last_shown_folder = None
                self._folders_shown = 0
                self._output_pending = None
                self._auth_failed_seen = False
                self._prime_failures_seen = False
                for line in self.sync_process.stdout:
                    if "[account-changed]" in line and "→" not in line:
                        self._ui(lambda: self.status.set(
                            _("Proton account changed — prime the cache (or "
                              "reset the mappings) to rebuild on the new "
                              "account.")))
                    if "[auth-failed]" in line:
                        self._auth_failed_seen = True
                    if line.startswith("@@DELETE-GUARD"):
                        item = _parse_delete_guard_line(line)
                        if item and item[0] not in [r[0] for r in refused]:
                            refused.append(item)
                    self._feed_output(line)      # affichage (brut ou épuré)
                    # Lignes @@ = protocole interne (@@PROGRESS pour la barre de
                    # progression, @@DELETE-GUARD pour la relance) : jamais au log
                    # (sinon rejouées à l'écran au re-filtrage, cf. _feed_output).
                    if not line.startswith("@@"):
                        logf.write(line)         # log disque : sortie complète
                        logf.flush()
                self._flush_pending_output()
                self.sync_process.wait()
            code = self.sync_process.returncode
            # Mode épuré : si aucun dossier n'a été affiché, l'écran serait vide ->
            # message explicite pour ne pas laisser croire à un plantage.
            if not self._verbose_flag and getattr(self, "_folders_shown", 0) == 0 and code == 0:
                self._append_output(_("  ✓ Nothing to update — everything is already in sync.") + "\n")
            if code == 5:
                # Terminé, mais des envois, listings ou dossiers ont échoué.
                # Avertissement : ni un plantage, ni une réussite.
                self._append_output("\n" + _("=== Finished with failures (code 5) — log: {p} ===").format(p=log_path) + "\n\n")
                self._ui(lambda: self.status.set(_("Sync finished with failures (code 5).")))
            else:
                self._append_output("\n" + _("=== Finished (code {c}) — log: {p} ===").format(c=code, p=log_path) + "\n\n")
                self._ui(lambda: self.status.set(_("Sync finished (code {c}).").format(c=code)))
            self._ui(self._hide_progress)   # filet : masquer la barre si un « done » a été manqué
            # Un vrai passage fait autorité sur l'état d'auth : s'il a rapporté un
            # échec d'authentification, l'indicateur doit le refléter (plus fiable
            # que la sonde de démarrage, qui peut donner un faux positif si le CLI
            # Proton a un token en cache).
            if getattr(self, "_auth_failed_seen", False):
                self._ui(self._mark_auth_disconnected)
            else:
                self._ui(self._mark_auth_connected)
            self._ui(self._reread_probe_line)
        except Exception as e:
            self._append_output("\n" + _("=== Launch error: {e} ===").format(e=e) + "\n\n")
            self._ui(lambda e=e: self.status.set(_("Error: {e}").format(e=e)))
            refused = []
        finally:
            self.sync_process = None
            # La colonne « Prêt » tout de suite, sans attendre le rafraîchissement
            # périodique (30 s) : un passage a pu amorcer un mapping (⏳ → ✅) ou
            # noter une vérification SHA1 (✅ → ✅✅). Constaté en production :
            # ~20 s d'attente après la fin du passage.
            self._ui(self._refresh_state_column)
            # Pas d'offre pour un dry-run, ni pour la relance déjà autorisée.
            offer = (refused and offer_mass_delete
                     and "--dry-run" not in cmd
                     and "--allow-mass-delete" not in cmd)
            if offer:
                snapshot = list(cmd)
                folders = list(refused)
                self._ui(lambda: self._ask_allow_mass_delete(snapshot, env, folders))
            else:
                self._ui(lambda: self.run_button.configure(state="normal"))
                self._ui(lambda: self.stop_button.configure(state="disabled"))

    def _ask_allow_mass_delete(self, cmd, env, refused):
        """Propose UNE relance du même passage, garde-fou levé pour les seuls
        dossiers refusés (--allow-mass-delete-in, un par dossier). Les autres
        dossiers restent protégés pendant la relance. Le drapeau reste
        utilisable en ligne de commande : ici il évite d'exiger un terminal
        pour vider un dossier volontairement."""
        shown = refused[:10]
        lines = []
        for path, n, t in shown:
            if t is None:
                lines.append("• " + _("{p}: the folder's size could not be "
                                      "measured").format(p=path))
            else:
                lines.append("• " + _("{p}: {n} of {t} items").format(
                    p=path, n=n, t=t))
        if len(refused) > len(shown):
            lines.append(_("… and {k} more").format(k=len(refused) - len(shown)))
        allowed = dlg_confirm(
            self,
            # Les refus des mappings deux sens arrivent ici aussi : des fichiers
            # supprimés sur Proton que le moteur n'a pas supprimés ici. Le
            # texte vaut donc pour les deux sens.
            _("The mass-deletion guard refused deletions in these Proton "
              "folders; nothing was deleted there, on either side:")
            + "\n\n" + "\n".join(lines)
            + "\n\n" + _(
                "Run this same pass again with the guard lifted for these "
                "folders only? It stays on for every other folder, and for "
                "every later pass."),
            title=_("Mass deletion refused"),
            kind="warning",
            ok_text=_("Allow this run"),
            cancel_text=_("Delete nothing"))
        if not allowed:
            self.run_button.configure(state="normal")
            self.stop_button.configure(state="disabled")
            return
        rerun = list(cmd)
        for path, _n, _t in refused:
            rerun += ["--allow-mass-delete-in", path]
        log_path = self._log_path()
        self._current_log_path = log_path
        self._append_output(
            _("=== Launch: {c} ===").format(c=" ".join(shlex.quote(c) for c in rerun)) + "\n")
        self._append_output(_("=== Log: {p} ===").format(p=log_path) + "\n\n")
        self.status.set(_("Sync in progress…"))
        self.run_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        threading.Thread(
            target=self._run_sync_thread,
            args=(rerun, env, log_path),
            kwargs={"offer_mass_delete": False},
            daemon=True,
        ).start()

    def on_stop_sync(self):
        # Casser une éventuelle attente de verrou (amorçage/reset patients).
        self._stop_requested = True
        # Capturer la référence AVANT de la tester : le finally d'un thread de
        # synchro peut poser self.sync_process = None entre le test et le
        # terminate() -> AttributeError. On travaille sur la copie locale.
        proc = self.sync_process
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            self._append_output("\n" + _("=== Interruption requested (terminate) ===") + "\n")
            self.status.set(_("Sync interrupted."))

    def _lock_is_busy(self, env=None):
        """True si le verrou moteur (~/.proton-drive-sync/proton_sync.lock) est actuellement tenu par
        un autre passage. Utilise --check-lock du moteur : une sonde qui teste
        EXACTEMENT le même flock puis le relâche aussitôt (non destructif, ne lance
        aucune synchro). Renvoie False en cas de doute (mieux vaut tenter le passage
        que rester bloqué à tort)."""
        try:
            e = env if env is not None else dict(os.environ)
            e.setdefault("PROTON_DRIVE_CLI", cli_path())
            r = subprocess.run(
                ["python3", DEFAULT_ENGINE, self.config_path, "--check-lock"],
                env=e, capture_output=True, text=True, timeout=15)
            # Convention moteur : code 0 = libre, code non nul = occupé.
            return r.returncode != 0
        except Exception:
            return False

    def _pass_running_warn(self):
        """M15 : True (et prévient) si un passage moteur tient le verrou. Les
        opérations qui MUTENT directement le cache sur disque (invalidation de
        l'amorçage lors d'un passage additif→miroir, déplacement d'un mapping)
        ne doivent pas s'exécuter pendant un passage : le moteur garde son cache
        EN MÉMOIRE et le réécrit intégralement à ses checkpoints, ce qui
        écraserait silencieusement la mutation du GUI (le sous-arbre « invalidé »
        ressusciterait). On prévient et on refuse ; l'utilisateur relance une fois
        le passage terminé. Réutilise la sonde non destructive --check-lock."""
        if self._lock_is_busy():
            dlg_warning(self, _("A sync is already running."),
                        title=_("Sync in progress"))
            return True
        return False

    # ---------- Amorçage du cache (passage complet ciblé, --delete corbeille) ----------
    def _cache_complete_count(self):
        """Nombre de dossiers marqués subtree_complete dans le cache du fichier
        actif (métrique de progression fiable, lue au fil de l'amorçage). Réutilise
        _read_cache_data (mémoïsé par mtime) — donc AUCUN parse supplémentaire quand
        _prime_tick lit déjà le cache au même instant."""
        data = self._read_cache_data()
        return sum(1 for v in data.values()
                   if isinstance(v, dict) and v.get("subtree_complete"))

    def on_prime_cache(self):
        """Amorce le cache : passage COMPLET `--delete` (corbeille) sur les mappings
        sélectionnés (ou tous si aucune sélection), qui marque subtree_complete et
        rend ces mappings « prêts pour le temps réel ». Orchestre tout : arrêt des
        démons et du timer, vérif de la session Proton, amorçage avec progression,
        puis redémarrage des démons. Une seule instance peut tourner à la fois."""
        if not self.config_path:
            dlg_info(self, _("Open or save a mappings file first."), title=_("No file"))
            return
        if self.dirty:
            if dlg_confirm(self, _("The mappings file has unsaved changes. "
                           "Save them before priming?"), title=_("Save first?"),
                           kind="question", ok_text=_("Save"), cancel_text=_("No")):
                self.on_save()
        if self.sync_process and self.sync_process.poll() is None:
            dlg_info(self, _("A sync is already running."), title=_("Already running"))
            return
        if not os.path.exists(DEFAULT_ENGINE):
            dlg_error(self, _("The engine was not found at:\n{p}").format(p=DEFAULT_ENGINE),
                      title=_("Engine not found"))
            return

        # Sélection -> sources (Q5). Aucune sélection -> tous les mappings (Q8=a).
        sel = self.tree.selection()
        if sel:
            try:
                chosen = [self.mappings[int(iid)] for iid in sel]
            except (ValueError, IndexError):
                chosen = list(self.mappings)
        else:
            chosen = list(self.mappings)
        # Un mapping deux sens n'a pas de cache d'envoi : son équivalent de
        # l'amorçage est le parcours complet (--twoway-full-check), lancé à part.
        sources = [m["source"] for m in chosen
                   if m.get("source") and sync_mode(m) == "upload"]
        twoway_sources = [m["source"] for m in chosen
                          if m.get("source") and sync_mode(m) == "twoway"]
        if not (sources or twoway_sources):
            dlg_info(self, _("No mapping to prime."), title=_("Nothing to do"))
            return
        n_all = len(sources) + len(twoway_sources)
        scope = (_("all {n} mapping(s)").format(n=n_all) if not sel
                 else _("{n} selected mapping(s)").format(n=n_all))

        # Amorçage piloté PAR LA CONFIG DE CHAQUE MAPPING — plus aucune option
        # dans ce dialogue. Le moteur reçoit --delete globalement, mais l'applique
        # mapping par mapping : `mapping_delete = delete and allow_delete` (voir
        # proton_sync). Donc chaque mapping suit SA vocation, en un seul passage :
        #   - corbeille vide  (allow_delete absent) -> additif : rien n'est supprimé
        #   - allow_delete coché                    -> miroir, vers la corbeille
        #     (delete_mode=permanent n'est plus honoré : corbeille aussi)
        # Le delete_mode est lui aussi lu par mapping. Pas besoin de regrouper en
        # lots : un unique passage --delete réalise nativement le comportement
        # « chaque mapping avec ses options ».
        names = "\n  • ".join(os.path.basename(s) for s in sources + twoway_sources)
        # La note vient AVANT la question finale : on la lit avant de répondre.
        twoway_note = ("\n\n" + _("Two-way mappings are not primed: they get a "
                       "full check instead, which lists Proton again and "
                       "reconciles both sides without deleting anything.")
                       if twoway_sources else "")
        # Que des deux sens : rien n'est amorcé, seul le parcours complet est dit.
        only_twoway = _("Full check of {scope}:\n  • {names}").format(
            scope=scope, names=names) + twoway_note
        if not dlg_confirm(
            self,
            only_twoway if not sources else
            _("This is a REAL pass, not a test — the Test (dry-run) option "
              "does not apply to priming.") + "\n\n" +
            _("Prime {scope}:\n  • {names}\n\n"
              "Each mapping is primed with the options set in its own "
              "configuration (the trash field): additive mappings upload without "
              "ever deleting; mirror mappings (to the trash) reconcile the "
              "destination. Once done, the mappings become available for real-time "
              "processing.\n\n"
              "The real-time consumer and the scheduled timer are paused during "
              "priming and restored afterwards. This can take a while on large "
              "folders (it is interruptible and resumes where it left off)."
              ).format(scope=scope, names=names) + twoway_note
            + "\n\n" + _("Start priming?"),
            title=_("Prime cache"), kind="question",
            ok_text=_("Start priming"), cancel_text=_("Cancel")):
            self.status.set(_("Priming cancelled."))
            return

        self.prime_button.configure(state="disabled")
        self.reset_button.configure(state="disabled")
        self.run_button.configure(state="disabled")
        self.cache_stop_button.configure(state="normal")
        self._prime_current = ""
        self._progress_kind = "prime"
        self._prime_running = True
        t = threading.Thread(target=self._prime_thread,
                             args=(sources, twoway_sources), daemon=True)
        t.start()
        self._prime_tick()

    def on_reset_mapping(self):
        """Réinitialise le(s) mapping(s) SÉLECTIONNÉ(s) : purge de leur cache (retour
        en ⏳) puis reconstruction via un passage --delete ciblé (identique à
        l'amorçage → cache armé subtree_complete + delete_synced). Option « vider
        aussi le dossier distant » (corbeille, sous garde-fou de montage).
        Idempotent : rejouable autant que voulu (⏳ → Réinitialiser ; ✅ → Lancer)."""
        if not self.config_path:
            dlg_info(self, _("Open or save a mappings file first."), title=_("No file"))
            return
        if self.dirty:
            if dlg_confirm(self, _("The mappings file has unsaved changes. "
                           "Save them before resetting?"), title=_("Save first?"),
                           kind="question", ok_text=_("Save"), cancel_text=_("No")):
                self.on_save()
        if self.sync_process and self.sync_process.poll() is None:
            dlg_info(self, _("A sync is already running."), title=_("Already running"))
            return
        if not os.path.exists(DEFAULT_ENGINE):
            dlg_error(self, _("The engine was not found at:\n{p}").format(p=DEFAULT_ENGINE),
                      title=_("Engine not found"))
            return

        # La réinitialisation EXIGE une sélection explicite (à la différence de
        # l'amorçage) : réinitialiser « tout » d'un coup serait rarement voulu et
        # potentiellement destructeur (avec vidage). Aucune sélection -> on informe.
        sel = self.tree.selection()
        if not sel:
            dlg_info(self, _("Select the mapping(s) to reset in the list first."),
                     title=_("No selection"))
            return
        try:
            chosen = [self.mappings[int(iid)] for iid in sel]
        except (ValueError, IndexError):
            dlg_info(self, _("Select the mapping(s) to reset in the list first."),
                     title=_("No selection"))
            return
        # Deux sens : pas de cache à purger ; le moteur oublie ce dont le
        # mapping se souvient (--twoway-reset) puis le rapproche sans rien
        # supprimer.
        sources = [m["source"] for m in chosen
                   if m.get("source") and sync_mode(m) == "upload"]
        twoway_sources = [m["source"] for m in chosen
                          if m.get("source") and sync_mode(m) == "twoway"]
        if not (sources or twoway_sources):
            dlg_info(self, _("No mapping to reset."), title=_("Nothing to do"))
            return

        names = "\n  • ".join(os.path.basename(s.rstrip("/"))
                              for s in sources + twoway_sources)
        # La note vient AVANT la question finale : on la lit avant de répondre.
        twoway_note = ("\n\n" + _("Two-way mappings are not purged: what "
                       "they remember is forgotten, then a pass brings both "
                       "sides together again without deleting anything — what "
                       "is only here is sent, what is only on Proton is "
                       "downloaded. Use it when the Proton folder of a mapping "
                       "no longer exists.")
                       if twoway_sources else "")
        only_twoway = _("Reset {n} selected two-way mapping(s):\n  • {names}").format(
            n=len(twoway_sources), names=names) + twoway_note
        if not sources:
            # Que des deux sens : la case de vidage n'aurait pas de sens (un
            # mapping deux sens n'est jamais vidé) ; elle n'est pas proposée.
            ok = dlg_confirm(self, only_twoway + "\n\n" + _("Start reset?"),
                             title=_("Reset mapping"), kind="warning",
                             ok_text=_("Start reset"), cancel_text=_("Cancel"))
            wipe = False
        else:
            ok, wipe = dlg_confirm_checkbox(
            self,
            _("Reset {n} selected mapping(s):\n  • {names}\n\n"
              "This PURGES their local cache (they fall back to ⏳ “pending”) and "
              "rebuilds them with a targeted pass — like priming. Each mapping is "
              "rebuilt according to ITS OWN configuration (the trash field): "
              "additive mappings come back ready for real-time without deleting "
              "anything; mirror mappings come back fully armed for their deletions "
              "(to the Proton trash).\n\n"
              "Optionally, tick below to also empty each mapping's REMOTE folder "
              "(sent to Proton TRASH, recoverable until emptied) before rebuilding — under "
              "the mount guard. You will purge the trash yourself once you have "
              "checked the re-upload succeeded.\n\n"
              "Real-time consumer and the scheduled timer are paused during the "
              "reset and restored afterwards. It is interruptible: to resume, just "
              "press Reset again (idempotent).").format(
                  n=len(sources) + len(twoway_sources), names=names)
            + twoway_note + "\n\n" + _("Start reset?"),
            checkbox_text=_("Also empty the remote folder (→ Proton trash)"),
            title=_("Reset mapping"), kind="warning",
            ok_text=_("Start reset"), cancel_text=_("Cancel"),
            checkbox_default=False)
        if not ok:
            self.status.set(_("Reset cancelled."))
            return
        # Le côté Proton d'un mapping deux sens peut tenir des fichiers qui
        # n'existent nulle part ailleurs : jamais vidé.
        if wipe and twoway_sources:
            dlg_warning(self, _("⚠ A two-way mapping cannot be wiped: its "
                                "Proton side can hold files that exist "
                                "nowhere else. Untick “Also empty the remote "
                                "folder”, or unselect it."), title=_("Reset"))
            self.status.set(_("Reset cancelled."))
            return

        # Vidage distant demandé ET destination appartenant à AUTRUI : second
        # verrou. Depuis le CLI 0.5.0, « vider le dossier distant » vide RÉELLEMENT
        # un dossier partagé — donc le travail de son propriétaire, vers SA
        # corbeille. Le vidage étant optionnel, on n'avertit que s'il est coché.
        if wipe:
            shared = [m for m in chosen
                      if str(m.get("dest_parent", "")).rstrip("/").startswith("/shared-with-me")]
            if shared:
                # On liste le sous-dossier RÉELLEMENT vidé, pas le dossier
                # partagé qui le contient : c'est lui, et lui seul, qui part à
                # la corbeille du propriétaire.
                names_shared = "\n  • ".join(
                    mapping_remote_path(m["dest_parent"], m.get("source", ""))
                    or m["dest_parent"] for m in shared)
                if not dlg_confirm(
                    self,
                    _("You asked to empty the remote folder, and {n} of the "
                      "selected mapping(s) write inside a folder shared with "
                      "you:\n  • {names}\n\n"
                      "Those subfolders sit in folders belonging to someone "
                      "else. Emptying them sends their content — including files "
                      "other people put there — to the OWNER'S trash. The rest of "
                      "their shared folders is not touched.\n\n"
                      "Empty these subfolders anyway?"
                      ).format(n=len(shared), names=names_shared),
                    title=_("Emptying inside a shared folder"), kind="warning",
                    ok_text=_("Empty anyway"), cancel_text=_("Cancel")):
                    self.status.set(_("Reset cancelled."))
                    return

        self.prime_button.configure(state="disabled")
        self.reset_button.configure(state="disabled")
        self.run_button.configure(state="disabled")
        self.cache_stop_button.configure(state="normal")
        self._prime_current = ""
        self._progress_kind = "reset"
        self._prime_running = True
        t = threading.Thread(target=self._reset_thread,
                             args=(sources, wipe, twoway_sources), daemon=True)
        t.start()
        self._prime_tick()

    def _prime_tick(self):
        """Rafraîchit la barre d'état pendant un passage orchestré (amorçage ou
        réinitialisation) : nombre de dossiers analysés (lu du cache) + dossier en
        cours (extrait du flux). Le vocabulaire suit self._progress_kind."""
        if not getattr(self, "_prime_running", False):
            return
        n = self._cache_complete_count()
        cur = getattr(self, "_prime_current", "")
        cur_txt = (" · " + cur) if cur else ""
        if getattr(self, "_progress_kind", "prime") == "reset":
            self.status.set(_("♻ Resetting — {n} folder(s) analyzed{c}").format(n=n, c=cur_txt))
        else:
            self.status.set(_("🌱 Priming — {n} folder(s) analyzed{c}").format(n=n, c=cur_txt))
        # Mettre à jour la colonne d'état en direct : les mappings passent à ✅ un à
        # un à mesure qu'ils sont consolidés (indicateur d'avancement mapping/mapping).
        try:
            self._refresh_state_column()
        except Exception:
            pass
        self.after(1500, self._prime_tick)

    # Nombre de chemins nommés dans la boîte d'avertissement avant résumé.
    _MAX_UNREADABLE_SHOWN = 8

    def _warn_unreadable(self):
        """Avertit, en fin d'amorçage, des dossiers qui n'ont pas pu être lus.

        À N'APPELER QUE depuis le fil principal (via self._ui) : c'est une
        fenêtre Tk.

        POURQUOI une boîte plutôt qu'une ligne de plus. Le détail a défilé des
        milliers de lignes plus haut et la fenêtre se referme ; sans cela,
        personne n'apprend que la sauvegarde d'un sous-arbre ne se fait plus.
        C'est exactement ce qui s'est produit en production en septembre —
        quatorze heures avant qu'on s'en aperçoive.

        La boîte appartient à l'INTERFACE, jamais au moteur : celui-ci tourne
        sans écran (timers, temps réel) et ne doit jamais attendre une réponse.
        Ici, l'utilisateur vient de lancer l'amorçage et attend devant.

        Rédaction : dire ce qui arrive concrètement, et BORNER ce qui n'est pas
        touché — sinon l'avertissement finit par être lu comme « tout est
        cassé » et devient inaudible."""
        chemins = getattr(self, "_prime_unreadable", [])
        if not chemins:
            return
        montres = chemins[:self._MAX_UNREADABLE_SHOWN]
        liste = "\n".join("  • " + p for p in montres)
        reste = len(chemins) - len(montres)
        if reste > 0:
            liste += "\n" + _("  … and {n} more").format(n=reste)
        dlg_warning(
            self,
            _("{n} folder(s) could not be read.\n\n"
              "{list}\n\n"
              "What this means: the contents of these folders are NOT being "
              "backed up, and real-time is disabled for them. Everything else "
              "synced normally.\n\n"
              "This is almost always a permissions change at the source. Once "
              "the folders are readable again, prime the cache to clear it.")
            .format(n=len(chemins), list=liste),
            title=_("Folders that could not be read"))

    def _twoway_full_check_cmd(self, sources, reset=False):
        """Commande du parcours complet des mappings deux sens `sources` : il
        relit Proton et réconcilie les deux côtés. Sans --delete : rien n'est
        supprimé. `reset` (Réinitialiser) : le moteur oublie d'abord ce dont
        ces mappings se souviennent (--twoway-reset), seule sortie quand leur
        dossier Proton a disparu ; le passage les rapproche alors comme au
        premier jour."""
        cmd = ["python3", DEFAULT_ENGINE, self.config_path, "-v",
               "--accept-account-change", "--twoway-full-check"]
        if reset:
            cmd.append("--twoway-reset")
        for s in sources:
            cmd += ["--only-source", s]
        return cmd

    def _prime_thread(self, sources, twoway_sources=(), verify_pending=False):
        """Enveloppe : construit la commande d'amorçage puis délègue à
        l'orchestration commune.

        --delete est TOUJOURS passé : le moteur l'applique mapping par mapping
        (`mapping_delete = delete and allow_delete`), donc les mappings additifs
        ne suppriment rien tandis que les mappings miroir réconcilient selon leur
        propre delete_mode. Un seul passage réalise « chaque mapping avec ses
        options »."""
        # --accept-account-change : ces deux actions (Amorcer/Réinitialiser)
        # sont PRÉCISÉMENT la voie de sortie prévue après un changement de
        # compte Proton — le moteur écarte alors l'ancien cache et reconstruit
        # pour le nouveau compte. Sans changement de compte, le drapeau est
        # sans effet.
        cmd = ["python3", DEFAULT_ENGINE, self.config_path, "--delete", "-v",
               "--accept-account-change"]
        if verify_pending:
            # « Vérifier ces dossiers » (changements sur Proton) : relire les
            # dossiers pas encore vérifiés ; arrêtée, la vérification reprend
            # où elle en était au lancement suivant.
            cmd.append("--verify-pending")
        for s in sources:
            cmd += ["--only-source", s]
        cmds = [cmd] if sources else []
        if twoway_sources:
            cmds.append(self._twoway_full_check_cmd(twoway_sources))
        self._orchestrated_run(cmds, "prime", len(sources) + len(twoway_sources))

    def _reset_thread(self, sources, wipe, twoway_sources=()):
        """Enveloppe : construit la commande de réinitialisation (--reset-source,
        + --wipe-remote si demandé) puis délègue à l'orchestration commune. Le
        moteur force lui-même --delete pour armer le cache (delete_synced)."""
        cmd = ["python3", DEFAULT_ENGINE, self.config_path, "-v",
               "--accept-account-change"]
        for s in sources:
            cmd += ["--reset-source", s]
        if wipe:
            cmd.append("--wipe-remote")
        cmds = [cmd] if sources else []
        if twoway_sources:
            cmds.append(self._twoway_full_check_cmd(twoway_sources, reset=True))
        self._orchestrated_run(cmds, "reset", len(sources) + len(twoway_sources))

    def _orchestrated_run(self, cmds, kind, n_sources):
        """Cœur COMMUN à l'amorçage (kind='prime') et à la réinitialisation
        (kind='reset') : vérif de la session Proton, arrêt du SEUL consommateur
        (le watcher reste actif), pause du timer, exécution du moteur avec
        affichage épuré/brut + progression, puis redémarrage du consommateur et du
        timer, et bilan X/Y prêts pour le temps réel. `cmds` : commandes déjà
        construites, lancées l'une après l'autre (envois, puis parcours complet
        des mappings deux sens, qui ne partage pas --delete) ; le code rendu est
        le premier non nul. Les deux appelants ne diffèrent que par leurs
        drapeaux. On ne duplique pas cette orchestration — les deux passages la partagent."""
        is_reset = (kind == "reset")
        if is_reset:
            header       = _("Resetting the mapping(s)")
            abort_status = _("Reset aborted: sign in to Proton first.")
            started_txt  = _("▶ Reset started ({n} mapping(s))…").format(n=n_sources)
        else:
            header       = _("Priming the cache")
            abort_status = _("Priming aborted: sign in to Proton first.")
            started_txt  = _("▶ Priming started ({n} mapping(s))…").format(n=n_sources)

        if not _HAS_REALTIME:
            self._append_output(_("[realtime_manager.py missing — cannot orchestrate daemons]") + "\n")
        # Drapeau du filet de sécurité (voir le finally) : True tant que le
        # consommateur/timer sont arrêtés SANS avoir été redémarrés. Défini
        # AVANT le try pour être toujours lisible dans le finally.
        daemons_stopped = False
        try:
            # 1) Vérifier la session Proton AVANT tout (inutile de lancer si le
            #    token va lâcher).
            self._append_output("\n=== " + header + " ===\n")
            if _HAS_REALTIME:
                self._append_output(_("🔑 Checking Proton session…") + "\n")
                # Sonde FIABILISÉE partagée (_check_auth_settled) : sérialisée
                # avec les autres sondes (focus, dialogue Configuration) et
                # tolérante au faux négatif transitoire (reprise après 2,5 s).
                # Un VRAI échec, lui, persiste sur les deux essais.
                ok = self._check_auth_settled()
                if not ok:   # False OU None (pas conclu) -> on ne lance pas
                    self._append_output(_("❌ Proton session unavailable — sign in "
                        "first (button “Sign in to Proton”), then prime again.") + "\n")
                    self._ui(lambda: self.status.set(abort_status))
                    return
                self._append_output(_("   ✓ session OK") + "\n")
                # 2) Arrêter SEULEMENT le consommateur (éviter la collision de
                #    verrou). Le WATCHER reste actif : il continue de capter les
                #    vrais changements locaux sur les mappings déjà prêts (marqueurs
                #    conservés, traités dès le retour du consommateur).
                self._append_output(_("⏸ Stopping the consumer (watcher kept running)…") + "\n")
                realtime_manager.stop_consumer()
                daemons_stopped = True
                self._append_output(_("⏸ Pausing the scheduled timer…") + "\n")
                if _HAS_SCHEDULE:
                    try:
                        schedule_manager.pause_timer()
                    except Exception:
                        pass

            # 3) Exécuter le moteur (commande déjà construite par l'appelant).
            os.makedirs(DEFAULT_LOG_DIR, exist_ok=True)
            log_path = self._log_path()
            self._current_log_path = log_path
            env = dict(os.environ)
            env["PROTON_DRIVE_CLI"] = cli_path()

            # 3a) ATTENTE PATIENTE DU VERROU (au lieu d'échouer en code 1). Le
            #     consommateur vient d'être arrêté, mais le watcher NAS ou une passe
            #     planifiée peut encore tenir le flock ~/.proton-drive-sync/proton_sync.lock ; et le
            #     consommateur peut mettre un instant à le relâcher. Plutôt que de
            #     laisser le moteur sortir immédiatement (« Une autre instance… »,
            #     code 1), on sonde le verrou (--check-lock, non destructif) et on
            #     réessaie toutes les ~3 s. Le bouton Arrêter pose _stop_requested
            #     et casse la boucle proprement. Le verrou lui-même n'est pas touché.
            self._stop_requested = False
            waited = False
            while self._lock_is_busy(env):
                if getattr(self, "_stop_requested", False):
                    self._append_output(_("⏹ Cancelled while waiting for the lock.") + "\n")
                    # B10 : différencier le message selon l'opération. Ce chemin
                    # est partagé par l'amorçage ET la réinitialisation ; afficher
                    # « Priming cancelled » après l'annulation d'un RESET était
                    # trompeur. Les deux msgid existent déjà au catalogue.
                    cancel_msg = _("Reset cancelled.") if is_reset else _("Priming cancelled.")
                    self._ui(lambda m=cancel_msg: self.status.set(m))
                    return
                if not waited:
                    self._append_output(_("⏳ Waiting for the lock to be released "
                        "(another pass is running)… (Stop to cancel)") + "\n")
                    waited = True
                time.sleep(3)
            if waited:
                self._append_output(_("🔓 Lock released — starting.") + "\n")

            self._append_output(started_txt + "\n\n")
            self._last_shown_folder = None
            self._folders_shown = 0
            self._output_pending = None
            self._auth_failed_seen = False
            self._prime_failures_seen = False
            # Dossiers locaux illisibles rencontrés pendant CE passage. Leur
            # contenu n'est pas sauvegardé et le temps réel y est désactivé :
            # c'est le genre de chose qu'on ne doit pas laisser filer dans un
            # journal de plusieurs milliers de lignes.
            self._prime_unreadable = []

            with open(log_path, "w", encoding="utf-8") as logf:
                code = 0
                for cmd in cmds:
                    if getattr(self, "_stop_requested", False):
                        break
                    self.sync_process = subprocess.Popen(
                        cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, bufsize=1)
                    for line in self.sync_process.stdout:
                        if "[account-changed]" in line and "→" not in line:
                            self._ui(lambda: self.status.set(
                                _("Proton account changed — prime the cache (or "
                                  "reset the mappings) to rebuild on the new "
                                  "account.")))
                        if "[auth-failed]" in line:
                            self._auth_failed_seen = True
                        # Le moteur sort en code 5 quand le passage se termine avec des échecs :
                        # c'est VOULU (il journalise et poursuit, jamais d'interruption
                        # d'un passage sans écran). Mais annoncer « code 0 » au GUI se
                        # lit comme une réussite — constaté le 1er septembre : 4 archives
                        # refusées par le serveur, dossier non mis en cache, et pourtant
                        # « Amorçage terminé (code 0) ». On repère donc le tag STABLE que
                        # le moteur émet quand des fichiers restent en échec (jamais le
                        # texte traduit — même principe que [auth-failed]).
                        if "[upload-failed]" in line:
                            self._prime_failures_seen = True
                        # Dossier local impossible à lister. Le moteur écrit
                        # l'étiquette et le chemin SEULS sur leur ligne (la raison
                        # traduite vient sur la suivante) : tout ce qui suit
                        # l'étiquette est donc le chemin, sans avoir à le découper
                        # dans une phrase traduite. Même principe que [upload-failed].
                        _i = line.find("[unreadable] ")
                        if _i >= 0:
                            _chemin = line[_i + len("[unreadable] "):].strip()
                            if _chemin and _chemin not in self._prime_unreadable:
                                self._prime_unreadable.append(_chemin)
                        self._feed_output(line)          # affichage (brut ou épuré)
                        # Lignes @@ non écrites au log (protocole interne, cf. B9/site 1).
                        if not line.startswith("@@"):
                            logf.write(line); logf.flush()   # log disque : sortie complète
                        # Extraire un chemin pour la barre de progression (dossier courant).
                        self._prime_current = self._extract_path(line) or self._prime_current
                    self._flush_pending_output()
                    self.sync_process.wait()
                    code = code or self.sync_process.returncode
            _echecs = getattr(self, "_prime_failures_seen", False) or code == 5
            if code == 5:
                _banner = (_("Reset finished with failures (code 5)") if is_reset
                           else _("Priming finished with failures (code 5)"))
                self._append_output("\n=== " + _banner + " ===\n")
            elif is_reset:
                self._append_output("\n=== " + (
                    _("Reset finished (code {c}) — but some files failed; those "
                      "folders will be retried").format(c=code) if _echecs
                    else _("Reset finished (code {c})").format(c=code)) + " ===\n")
            else:
                self._append_output("\n=== " + (
                    _("Priming finished (code {c}) — but some files failed; those "
                      "folders will be retried").format(c=code) if _echecs
                    else _("Priming finished (code {c})").format(c=code)) + " ===\n")
            if getattr(self, "_auth_failed_seen", False):
                self._ui(self._mark_auth_disconnected)
            else:
                self._ui(self._mark_auth_connected)
            self._ui(self._reread_probe_line)

            # 4) Redémarrer le consommateur et le timer.
            if _HAS_REALTIME:
                self._append_output(_("▶ Restarting the consumer…") + "\n")
                realtime_manager.start_consumer()
                if _HAS_SCHEDULE:
                    try:
                        schedule_manager.resume_timer()
                        self._append_output(_("▶ Scheduled timer restored.") + "\n")
                    except Exception:
                        pass
                daemons_stopped = False   # redémarrage normal effectué
                ready, total = realtime_manager.mappings_ready_count(self.config_path)
                self._append_output(_("✓ {r}/{t} mapping(s) now ready for real-time.").format(r=ready, t=total) + "\n\n")
                self._ui(self._warn_unreadable)
                if is_reset:
                    self._ui(lambda: self.status.set(
                        _("Reset done — {r}/{t} mapping(s) ready for real-time.").format(r=ready, t=total)))
                else:
                    self._ui(lambda: self.status.set(
                        _("Priming done — {r}/{t} mapping(s) ready for real-time.").format(r=ready, t=total)))
            else:
                self._ui(self._warn_unreadable)
                if is_reset:
                    self._ui(lambda: self.status.set(_("Reset finished (code {c}).").format(c=code)))
                else:
                    self._ui(lambda: self.status.set(_("Priming finished (code {c}).").format(c=code)))
            if code == 5:
                # Écrase le statut « prêt » : un code 5 n'est pas une réussite.
                self._ui(lambda: self.status.set(_("Finished with failures (code 5).")))
        except Exception as e:
            if is_reset:
                self._append_output("\n=== " + _("Reset error: {e}").format(e=e) + " ===\n")
                self._ui(lambda e=e: self.status.set(_("Reset error: {e}").format(e=e)))
            else:
                self._append_output("\n=== " + _("Priming error: {e}").format(e=e) + " ===\n")
                self._ui(lambda e=e: self.status.set(_("Priming error: {e}").format(e=e)))
        finally:
            # FILET DE SÉCURITÉ : si le consommateur/timer ont été arrêtés mais
            # que le redémarrage normal (étape 4) n'a pas eu lieu — annulation
            # pendant l'attente du verrou (return), ou exception en cours de
            # route —, on les redémarre ICI. Sans ce filet, un simple clic sur
            # Arrêter pendant « Waiting for the lock… » laissait le temps réel
            # ET le passage nocturne arrêtés indéfiniment, en silence — pour un
            # logiciel de sauvegarde, c'est pire que l'erreur affichée.
            if _HAS_REALTIME and daemons_stopped:
                try:
                    self._append_output(_("▶ Restarting the consumer…") + "\n")
                    realtime_manager.start_consumer()
                    if _HAS_SCHEDULE:
                        try:
                            schedule_manager.resume_timer()
                            self._append_output(_("▶ Scheduled timer restored.") + "\n")
                        except Exception:
                            pass
                except Exception:
                    pass
            self.sync_process = None
            self._prime_running = False
            self._ui(lambda: self.prime_button.configure(state="normal"))
            self._ui(lambda: self.reset_button.configure(state="normal"))
            self._ui(lambda: self.run_button.configure(state="normal"))
            self._ui(lambda: self.cache_stop_button.configure(state="disabled"))
            # Rafraîchir la colonne « Prêt » IMMÉDIATEMENT à la fin du passage.
            # Sans ça, _prime_tick (1,5 s) vient de s'arrêter et seul le tick lent
            # (30 s) finirait par mettre à jour l'affichage -> le crochet ✅
            # apparaissait avec un délai « aléatoire ». On invalide d'abord le
            # cache mémoïsé (par mtime) pour lire la version fraîche que le moteur
            # vient d'écrire, puis on redessine la colonne.
            def _final_state_refresh():
                self._cache_memo = None
                self._refresh_state_column()
            self._ui(_final_state_refresh)
            # Filet : la toute dernière écriture atomique du cache par le moteur
            # peut arriver un instant après ce finally. Un second rafraîchissement
            # ~1,2 s plus tard rattrape ce décalage sans attendre le tick lent.
            self.after(1200, _final_state_refresh)

    @staticmethod
    def _extract_path(line):
        """Meilleur effort : renvoie le nom du dossier mentionné dans une ligne de
        sortie (pour l'afficher comme « dossier en cours »). Extraction par POSITION
        (après le séparateur « : » ou « => »), car un chemin peut contenir des
        ESPACES (ex. « Personne - Alex ») — un découpage par espaces le
        tronquerait. None si aucun chemin absolu."""
        s = line.rstrip("\n")
        # Prendre ce qui suit le dernier « => » ou le premier « : », puis isoler le
        # segment commençant par « / ».
        for sep in (" => ", "=> "):
            if sep in s:
                s = s.split(sep, 1)[1]
                break
        else:
            if ": " in s:
                s = s.split(": ", 1)[1]
        s = s.strip()
        idx = s.find("/")
        if idx == -1:
            return None
        path = s[idx:].strip()
        # Si la ligne mentionne une action après le chemin (rare), on garde tel
        # quel : l'immense majorité des lignes finissent par le chemin.
        if "." in os.path.basename(path):   # ressemble à un fichier -> dossier parent
            path = os.path.dirname(path)
        return os.path.basename(path) if path else None


# ============================================================
#  Fenêtre de gestion de la planification systemd
# ============================================================
class ProtonChangesDialog(tk.Toplevel):
    """Les changements faits sur Proton, dans le dossier d'un mapping à sens
    unique, par autre chose que l'application (le site, un autre appareil…),
    tels que le flux d'événements les a vus ; et les dossiers dont l'image
    peut avoir manqué un changement. « Effacer le signal » : l'utilisateur les
    a vus. Le passage suivant remet Proton d'accord avec les fichiers d'ici ;
    l'effacement ne change rien à cela."""

    KINDS = {
        "added": lambda: _("Added on Proton"),
        "modified": lambda: _("Modified on Proton"),
        "removed": lambda: _("Removed from Proton (trash, deleted or moved out)"),
        "renamed": lambda: _("Renamed on Proton"),
    }

    def __init__(self, parent, mapping, db_path, excluded=None):
        super().__init__(parent)
        self.withdraw()
        self.parent = parent
        self.mapping = mapping
        self.db_path = db_path
        self.excluded = excluded
        self.root_path = mapping_remote_root(mapping)
        self.title(_("Changes on Proton"))
        self.transient(parent)
        alerts, unverified, since, total = self._read()
        self._build(alerts, unverified, since, total)
        self._place()
        self.deiconify()
        _safe_grab(self)

    def _read(self):
        if _SDB is None or not self.db_path:
            return [], [], None, 0
        try:
            with _SDB.SyncDB(self.db_path) as db:
                folders, since, total = db.verification_progress(
                    self.root_path, self.excluded)
                return db.alerts(self.root_path), folders, since, total
        except Exception:
            return [], [], None, 0

    def _build(self, alerts, unverified, since, total=0):
        name = os.path.basename(os.path.normpath(self.mapping.get("source") or ""))
        # Boutons d'abord (côté bas) : à court de place, c'est la liste qui
        # rétrécit, jamais eux.
        bar = ttk.Frame(self, padding=(10, 6))
        bar.pack(side="bottom", fill="x")
        ttk.Button(bar, text=_("Close"), command=self.destroy).pack(side="right", padx=2)
        self.clear_button = ttk.Button(bar, text=_("Clear the signal"),
                                       command=self._clear,
                                       state="normal" if alerts else "disabled")
        self.clear_button.pack(side="right", padx=2)

        check = ttk.LabelFrame(self, text=_("Folders not verified"), padding=8)
        check.pack(side="bottom", fill="x", padx=10, pady=(0, 6))
        if since is None:
            text = _("The event stream is not followed for this mapping (events "
                     "probe not installed or not signed in): changes made "
                     "elsewhere cannot be seen.")
        elif unverified:
            text = _("{n} folder(s) of this mapping were not read again since "
                     "the event stream has been followed ({date}): a change made "
                     "there before then may have been missed.").format(
                         n=len(unverified), date=time.strftime(
                             "%Y-%m-%d %H:%M", time.localtime(since)))
            done = total - len(unverified)
            if done > 0:
                # Une vérification a commencé puis s'est arrêtée (ou des
                # dossiers ont été relus par d'autres passages) : où elle en est.
                text += " " + _(
                    "This mapping was partly analysed for tracking: {v} "
                    "folder(s) out of {t} are already verified. « 🔍 Check "
                    "these folders » resumes the analysis where it was.").format(
                        v=done, t=total)
            else:
                text += " " + _(
                    "« 🔍 Check these folders » starts the analysis; if you "
                    "stop it, it will resume where it was.")
        else:
            text = _("Every folder of this mapping is verified: what is shown "
                     "above is complete.")
        ttk.Label(check, text=text, wraplength=620, justify="left").pack(
            side="top", anchor="w")
        if since is not None and unverified:
            ttk.Button(check, text=_("🔍 Check these folders"),
                       command=self._verify).pack(side="top", anchor="w",
                                                   pady=(6, 0))

        top = ttk.Frame(self, padding=(10, 10, 10, 4))
        top.pack(side="top", fill="x")
        ttk.Label(top, wraplength=620, justify="left", text=(
            _("Mapping: {name}  →  {remote}").format(name=name, remote=self.root_path)
            + "\n\n" + _(
                "These changes were made on Proton by something else than this "
                "application (the website, another device…). The next pass puts "
                "Proton back in line with the files here: what was removed or "
                "modified there is sent again; what was added there goes to the "
                "trash only in a mirror mapping."))).pack(anchor="w")

        body = ttk.Frame(self, padding=(10, 0, 10, 6))
        body.pack(side="top", fill="both", expand=True)
        cols = ("when", "what", "path")
        self.list = ttk.Treeview(body, columns=cols, show="headings", height=8)
        # La colonne « Ce qui s'est passé » prend la largeur de son plus long
        # libellé, mesurée dans la police nommée des cellules (jamais une
        # police jetable ; aucun emoji dans ces libellés) : en français, le
        # libellé du retrait est bien plus long qu'en anglais.
        try:
            import tkinter.font as tkfont
            cell = tkfont.nametofont("TkDefaultFont")
            what_w = max(cell.measure(label()) for label in self.KINDS.values()) + 24
        except Exception:
            what_w = 420
        for col, head, width in (("when", _("When"), 130),
                                 ("what", _("What happened"), max(340, what_w)),
                                 ("path", _("Path in the mapping"), 270)):
            self.list.heading(col, text=head)
            self.list.column(col, width=width, anchor="w", stretch=(col == "path"))
        vsb = ttk.Scrollbar(body, orient="vertical", command=self.list.yview)
        self.list.configure(yscrollcommand=vsb.set)
        self.list.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        if not alerts:
            self.list.insert("", "end", values=("", _("No change made elsewhere."), ""))
        for a in alerts:
            what = self.KINDS.get(a["kind"], lambda: a["kind"])()
            path = a["rel_path"]
            if a["kind"] == "renamed" and a.get("other"):
                path = _("{old}  →  {new}").format(old=a["other"], new=path)
            self.list.insert("", "end", values=(
                time.strftime("%Y-%m-%d %H:%M", time.localtime(a["seen_at"])),
                what, path))

    def _place(self):
        """Taille du contenu, plafonnée à 90 % de l'écran ; position bornée
        aux deux bouts pour rester entièrement visible."""
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(max(780, self.winfo_reqwidth()), int(sw * 0.90))
        h = min(max(420, self.winfo_reqheight()), int(sh * 0.90))
        try:
            px = self.parent.winfo_rootx() + (self.parent.winfo_width() - w) // 2
            py = self.parent.winfo_rooty() + (self.parent.winfo_height() - h) // 2
        except tk.TclError:
            px, py = (sw - w) // 2, (sh - h) // 2
        x = max(0, min(px, sw - w))
        y = max(0, min(py, sh - h))
        self.minsize(min(520, w), min(320, h))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _clear(self):
        try:
            with _SDB.SyncDB(self.db_path) as db:
                db.clear_alerts(self.root_path)
        except Exception as exc:
            dlg_error(self, _("The signal could not be cleared: {e}").format(e=exc),
                      title=_("Changes on Proton"))
            return
        try:
            self.parent._refresh_state_column()
            self.parent.status.set(_("Signal cleared."))
        except Exception:
            pass
        self.destroy()

    def _verify(self):
        source = self.mapping.get("source")
        self.destroy()
        self.parent.on_verify_mapping(source)


class ScheduleDialog(tk.Toplevel):
    """Fenêtre de gestion complète de la planification (timer systemd --user).

    Affiche l'état courant et permet : installer/mettre à jour, changer l'heure,
    basculer Option A/B (--delete), activer/désactiver le timer, lancer un
    passage immédiat. Le linger (qui exige sudo) est affiché mais non modifié.
    """

    # Fréquences proposées + jours de la semaine (libellé FR -> jeton systemd).
    FREQ_LABELS = [_("Daily"), _("Weekly"), _("Hourly")]
    DOW = [(_("Monday"), "Mon"), (_("Tuesday"), "Tue"), (_("Wednesday"), "Wed"),
           (_("Thursday"), "Thu"), (_("Friday"), "Fri"), (_("Saturday"), "Sat"),
           (_("Sunday"), "Sun")]

    def __init__(self, parent, mappings_path):
        super().__init__(parent)
        self.parent = parent
        self.mappings_path = mappings_path
        self.title(_("Sync schedule"))
        # Dimensionnement résolution-conscient : la taille voulue (660x680)
        # dépasse un écran 1024x600 (l'autre poste). On plafonne à ~90 % de la
        # hauteur / ~95 % de la largeur de l'écran, et on abaisse la minsize en
        # conséquence pour que la fenêtre ne puisse JAMAIS exiger plus grand que
        # l'écran. Le bouton Fermer est packé côté bas EN PREMIER (voir _build) :
        # il reste ancré et atteignable même si le contenu est comprimé.
        _sw, _sh = self.winfo_screenwidth(), self.winfo_screenheight()
        _w, _h = min(660, int(_sw * 0.95)), min(680, int(_sh * 0.90))
        self.geometry(f"{_w}x{_h}")
        self.minsize(min(620, _w), min(640, _h))
        self.transient(parent)
        _safe_grab(self)

        self._build()
        self._refresh()

    def _build(self):
        # Bouton Fermer réservé EN PREMIER (côté bas) pour qu'il ne soit jamais
        # tronqué, même si le contenu au-dessus déborde.
        ttk.Button(self, text=_("Close"), command=self.destroy).pack(side="bottom", pady=8)

        # Zone d'état (haut)
        state_frame = ttk.LabelFrame(self, text=_("Current state"), padding=10)
        state_frame.pack(side="top", fill="x", padx=10, pady=(10, 6))
        self.state_text = tk.StringVar(value=_("Reading…"))
        ttk.Label(state_frame, textvariable=self.state_text, justify="left",
                  font=("monospace", 9)).pack(anchor="w")

        # Zone réglages
        cfg = ttk.LabelFrame(self, text=_("Settings"), padding=10)
        cfg.pack(side="top", fill="x", padx=10, pady=6)

        # Fichier de mappings visé (info)
        ttk.Label(cfg, text=_("Scheduled mappings file:"),
                  font=("", 9, "bold")).pack(anchor="w")
        ttk.Label(cfg, text=self.mappings_path, foreground="#445",
                  font=("monospace", 9), wraplength=580).pack(anchor="w", pady=(0, 8))

        # Fréquence + jour (si hebdo) + heure
        frow = ttk.Frame(cfg)
        frow.pack(anchor="w", fill="x", pady=2)
        ttk.Label(frow, text=_("Frequency: ")).pack(side="left")
        self.freq_var = tk.StringVar(value=_("Daily"))
        self.freq_combo = ttk.Combobox(frow, textvariable=self.freq_var,
                                       values=self.FREQ_LABELS,
                                       state="readonly", width=16)
        self.freq_combo.pack(side="left")
        self.freq_combo.bind("<<ComboboxSelected>>", lambda e: self._update_freq_state())

        ttk.Label(frow, text=_("   Day: ")).pack(side="left")
        self.day_var = tk.StringVar(value=_("Sunday"))
        self.day_combo = ttk.Combobox(frow, textvariable=self.day_var,
                                       values=[lab for lab, _tok in self.DOW],
                                       state="disabled", width=11)
        self.day_combo.pack(side="left")

        ttk.Label(frow, text=_("   Time: ")).pack(side="left")
        self.hour_var = tk.StringVar(value="03:00")
        self.hour_combo = ttk.Combobox(frow, textvariable=self.hour_var,
                                       values=[f"{h:02d}:00" for h in range(24)],
                                       state="readonly", width=7)
        self.hour_combo.pack(side="left")

        # Option suppression (A/B)
        self.delete_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            cfg,
            text=_("Option B — propagate deletions in the schedule (--delete)"),
            variable=self.delete_var).pack(anchor="w", pady=(8, 0))
        ttk.Label(
            cfg,
            text=_("Unchecked = Option A (additive, recommended). Checked = mirror: "
                 "local deletions propagate automatically at night."),
            foreground="#666", wraplength=580, justify="left").pack(anchor="w", pady=(0, 4))

        # Boutons d'action
        actions = ttk.LabelFrame(self, text=_("Actions"), padding=10)
        actions.pack(side="top", fill="x", padx=10, pady=6)
        row1 = ttk.Frame(actions); row1.pack(anchor="w", fill="x", pady=2)
        ttk.Button(row1, text=_("💾 Install / Update"),
                   command=self.on_apply).pack(side="left", padx=2)
        self.enable_btn = ttk.Button(row1, text=_("▶ Enable the timer"),
                                     command=self.on_enable)
        self.enable_btn.pack(side="left", padx=2)
        self.disable_btn = ttk.Button(row1, text=_("⏸ Disable the timer"),
                                      command=self.on_disable)
        self.disable_btn.pack(side="left", padx=2)
        row2 = ttk.Frame(actions); row2.pack(anchor="w", fill="x", pady=2)
        ttk.Button(row2, text=_("🧪 Run a pass now"),
                   command=self.on_run_now).pack(side="left", padx=2)
        ttk.Button(row2, text=_("🔄 Refresh state"),
                   command=self._refresh).pack(side="left", padx=2)
        ttk.Button(row2, text=_("📜 Run history…"),
                   command=self.on_show_journal).pack(side="left", padx=2)

        # Zone linger (info + rappel commande copiable)
        self.linger_frame = ttk.LabelFrame(self, text=_("Linger (persistence)"), padding=10)
        self.linger_frame.pack(side="top", fill="x", padx=10, pady=6)
        self.linger_text = tk.StringVar(value="")
        ttk.Label(self.linger_frame, textvariable=self.linger_text, justify="left",
                  wraplength=580).pack(anchor="w")

        # Ligne commande copiable (visible seulement si linger inactif).
        self.linger_cmd_row = ttk.Frame(self.linger_frame)
        # (pack/forget géré dynamiquement dans _refresh)
        self.linger_cmd_var = tk.StringVar(value="")
        # Entry en lecture seule mais sélectionnable (donc copiable à la souris).
        self.linger_cmd_entry = ttk.Entry(self.linger_cmd_row,
                                          textvariable=self.linger_cmd_var,
                                          font=("monospace", 9), state="readonly")
        self.linger_cmd_entry.pack(side="left", fill="x", expand=True)
        ttk.Button(self.linger_cmd_row, text=_("📋 Copy"),
                   command=self._copy_linger_cmd).pack(side="left", padx=(6, 0))

    def _copy_linger_cmd(self):
        cmd = self.linger_cmd_var.get()
        if cmd:
            self.clipboard_clear()
            self.clipboard_append(cmd)

    def _refresh(self):
        st = schedule_manager.status()
        lines = []
        lines.append(_("Service installed : {v}").format(v=_("yes") if st['service_exists'] else _("no")))
        lines.append(_("Timer installed   : {v}").format(v=_("yes") if st['timer_exists'] else _("no")))
        lines.append(_("Timer active      : {v}").format(v=_("yes") if st['timer_active'] else _("no")))
        if st["calendar"]:
            lines.append(_("Scheduled         : {v}").format(v=self._humanize_calendar(st['calendar'])))
        if st["mappings_path"]:
            lines.append(_("Scheduled mappings: {v}").format(v=st['mappings_path']))
        opt = _("B (deletions active)") if st["delete"] else _("A (additive)")
        lines.append(_("Mode              : Option {v}").format(v=opt))
        if st["next_run"]:
            lines.append(_("Next run          : {v}").format(v=st['next_run']))
        self.state_text.set("\n".join(lines))

        # Synchroniser les contrôles avec l'état lu
        self.delete_var.set(bool(st["delete"]))
        if st["calendar"]:
            self._set_controls_from_calendar(st["calendar"])
        else:
            self._update_freq_state()

        # Boutons activer/désactiver selon l'état
        if st["timer_active"]:
            self.enable_btn.config(state="disabled")
            self.disable_btn.config(state="normal")
        else:
            self.enable_btn.config(state="normal" if st["timer_exists"] else "disabled")
            self.disable_btn.config(state="disabled")

        # Linger
        if st["linger"]:
            self.linger_text.set(_("✅ Linger active — the schedule survives "
                                 "logout and reboots."))
            # Cacher la ligne commande (inutile quand le linger est actif).
            self.linger_cmd_row.pack_forget()
            self.linger_cmd_var.set("")
        else:
            self.linger_text.set(
                _("⚠ Linger inactive. Without it, the schedule only runs while "
                "a session is open. To enable it (admin rights required, once), "
                "copy and run this command in a terminal:"))
            # Afficher la commande dans un champ copiable + bouton Copier.
            self.linger_cmd_var.set(schedule_manager.linger_command())
            self.linger_cmd_row.pack(side="top", fill="x", pady=(6, 0))

    # ---------- Fréquence : construction / lecture du OnCalendar ----------
    def _update_freq_state(self):
        """Active le champ Jour uniquement en hebdomadaire ; grise l'Heure quand
        « Toutes les heures » (sans objet)."""
        freq = self.freq_var.get()
        self.day_combo.config(state="readonly" if freq == _("Weekly") else "disabled")
        self.hour_combo.config(state="disabled" if freq == _("Hourly") else "readonly")

    def _dow_token(self, label):
        for lab, tok in self.DOW:
            if lab == label:
                return tok
        return "Sun"

    def _dow_label(self, token):
        for lab, tok in self.DOW:
            if tok == token:
                return lab
        return _("Sunday")

    def _build_calendar(self):
        """Construit la valeur OnCalendar à partir des trois contrôles."""
        freq = self.freq_var.get()
        if freq == _("Hourly"):
            return "*-*-* *:00:00"
        hh = self.hour_var.get().split(":")[0]
        if freq == _("Weekly"):
            return f"{self._dow_token(self.day_var.get())} *-*-* {hh}:00:00"
        return f"*-*-* {hh}:00:00"  # Quotidien

    def _set_controls_from_calendar(self, cal):
        """Positionne fréquence/jour/heure d'après un OnCalendar lu."""
        import re
        if re.fullmatch(r"\*-\*-\* \*:00:00", cal):
            self.freq_var.set(_("Hourly"))
        else:
            m = re.fullmatch(r"([A-Za-z]{3}) \*-\*-\* (\d{2}):00:00", cal)
            if m:
                self.freq_var.set(_("Weekly"))
                self.day_var.set(self._dow_label(m.group(1)))
                self.hour_var.set(f"{m.group(2)}:00")
            else:
                m = re.fullmatch(r"\*-\*-\* (\d{2}):00:00", cal)
                if m:
                    self.freq_var.set(_("Daily"))
                    self.hour_var.set(f"{m.group(1)}:00")
                # sinon : format non reconnu — on laisse les contrôles tels quels
        self._update_freq_state()

    def _humanize_calendar(self, cal):
        """Rend un OnCalendar lisible pour la zone d'état."""
        import re
        if not cal:
            return None
        if re.fullmatch(r"\*-\*-\* \*:00:00", cal):
            return _("Hourly")
        m = re.fullmatch(r"([A-Za-z]{3}) \*-\*-\* (\d{2}):00:00", cal)
        if m:
            return _("Weekly — {d} at {h}:00").format(d=self._dow_label(m.group(1)), h=m.group(2))
        m = re.fullmatch(r"\*-\*-\* (\d{2}):00:00", cal)
        if m:
            return _("Daily at {h}:00").format(h=m.group(1))
        return cal

    def on_apply(self):
        cal = self._build_calendar()
        delete = self.delete_var.get()
        # Confirmation renforcée si on active l'Option B
        if delete:
            if not dlg_confirm(
                self,
                _("You are enabling Option B: the scheduled sync will "
                "AUTOMATICALLY propagate local deletions to Proton (according "
                "to each mapping's settings), without intervention.\n\n"
                "Safety nets: a several-hour window before execution, and the "
                "Proton trash (mappings in trash mode), which keeps items "
                "until you empty it — so purge it to reclaim space.\n\n"
                "Make sure you have tested --delete manually first. "
                "Continue?"),
                title=_("Enable automatic deletions?"), kind="warning",
                ok_text=_("Enable Option B"), cancel_text=_("Cancel")):
                return
        # Rappel de divergence : si le service planifié installé vise un AUTRE
        # fichier que celui qu'on s'apprête à appliquer (le fichier en cours
        # d'édition), prévenir — cela va re-pointer la planification.
        installed = schedule_manager.read_service_mappings_path()
        if (installed and os.path.realpath(installed)
                != os.path.realpath(self.mappings_path)):
            if not dlg_confirm(
                self,
                _("The scheduled service currently uses:\n  {old}\n"
                "You are installing:\n  {new}\n\n"
                "This will switch the schedule to the file you are editing. "
                "Continue?").format(old=os.path.basename(installed),
                                    new=os.path.basename(self.mappings_path)),
                title=_("Active mappings file change"), kind="warning",
                ok_text=_("Confirm the change"),
                cancel_text=_("Cancel (keep the current file)")):
                return
        if not confirm_cross_file_install(
                self, self.mappings_path, [running_mappings_files()[1]]):
            return
        ok, msg = schedule_manager.install_or_update(
            self.mappings_path, on_calendar=cal, delete=delete, enable=True)
        if ok:
            dlg_info(self, msg, title=_("Schedule"))
        else:
            dlg_error(self, msg, title=_("Schedule"))
        self._refresh()

    def on_enable(self):
        ok, msg = schedule_manager.enable_timer()
        (dlg_success if ok else dlg_error)(self, msg, title="Timer")
        self._refresh()

    def on_disable(self):
        ok, msg = schedule_manager.disable_timer()
        (dlg_success if ok else dlg_error)(self, msg, title="Timer")
        self._refresh()

    def on_run_now(self):
        ok, msg = schedule_manager.run_now()
        (dlg_info if ok else dlg_error)(self, msg, title=_("Manual run"))
        self._refresh()

    def on_show_journal(self):
        # Sous-fenêtre modale par-dessus la Planification : on attend sa fermeture
        # puis on rétablit le grab de ScheduleDialog (qui l'avait pris à l'ouverture).
        dlg = PlanificationJournalDialog(self)
        self.wait_window(dlg)
        try:
            self.grab_set()
        except Exception:
            pass


# ============================================================
#  Fenêtre du journal de la planification (passages nocturnes)
# ============================================================
class PlanificationJournalDialog(tk.Toplevel):
    """Consultation du journal des passages planifiés.

    Par défaut : la DERNIÈRE exécution, isolée par son InvocationID (pas un nombre
    de lignes arbitraire). Un sélecteur de date permet de remonter à un jour
    précis. Une ligne de résumé en tête donne le résultat du dernier passage
    (succès / échec + code), ce qui rend visible d'un coup d'œil une collision de
    verrou ou un échec qui, sinon, ne se voit que dans journalctl.

    Aucun fichier n'est créé : on lit le journal systemd (borné et auto-purgé)."""

    def __init__(self, parent):
        super().__init__(parent)
        install_ui_pump(self)                # canal fil-secondaire → fil principal
        self.parent = parent
        self.title(_("Schedule run history"))
        # Plafonnement résolution-conscient (cf. ScheduleDialog) : 900x620
        # débordait en 1024x600. Bouton Fermer packé côté bas en premier -> reste
        # visible même si la hauteur est plafonnée.
        _sw, _sh = self.winfo_screenwidth(), self.winfo_screenheight()
        _w, _h = min(900, int(_sw * 0.95)), min(620, int(_sh * 0.90))
        self.geometry(f"{_w}x{_h}")
        self.minsize(min(700, _w), min(480, _h))
        self.transient(parent)
        _safe_grab(self)
        self._build()
        self._load_last_run()  # vue par défaut : dernière exécution

    def _build(self):
        ttk.Button(self, text=_("Close"), command=self.destroy).pack(side="bottom", pady=8)

        # Résumé du dernier passage (haut)
        top = ttk.LabelFrame(self, text=_("Last run"), padding=10)
        top.pack(side="top", fill="x", padx=10, pady=(10, 6))
        self.summary_var = tk.StringVar(value=_("Reading…"))
        ttk.Label(top, textvariable=self.summary_var, justify="left",
                  font=("monospace", 9)).pack(anchor="w")

        # Barre d'actions
        bar = ttk.Frame(self)
        bar.pack(side="top", fill="x", padx=10, pady=(0, 6))
        ttk.Button(bar, text=_("⟲ Last run"),
                   command=self._load_last_run).pack(side="left", padx=2)
        ttk.Button(bar, text=_("📅 Pick a date…"),
                   command=self._pick_date).pack(side="left", padx=2)
        self.view_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.view_var,
                  foreground="#445").pack(side="left", padx=8)

        # Zone journal : Text + scrollbars verticale ET horizontale (wrap="none"
        # pour garder une ligne par entrée et lire les longs chemins).
        body = ttk.LabelFrame(self, text=_("Log"), padding=6)
        body.pack(side="top", fill="both", expand=True, padx=10, pady=(0, 6))
        inner = ttk.Frame(body)
        inner.pack(fill="both", expand=True)
        self.log = tk.Text(inner, wrap="none", font=("monospace", 9),
                           state="disabled")
        vsb = ttk.Scrollbar(inner, orient="vertical", command=self.log.yview)
        hsb = ttk.Scrollbar(inner, orient="horizontal", command=self.log.xview)
        self.log.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        inner.rowconfigure(0, weight=1)
        inner.columnconfigure(0, weight=1)

    def _set_log(self, text):
        if not self.winfo_exists():
            return
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("end", text)
        self.log.see("1.0")
        self.log.configure(state="disabled")

    def _refresh_summary(self):
        s = schedule_manager.last_run_summary()
        if not s:
            self.summary_var.set(
                _("(state unavailable — the scheduled service may never have run)"))
            return
        when = s.get("when") or "—"
        self.summary_var.set(_("{when}\nResult: {label}").format(when=when, label=s.get("label", "—")))

    def _load_last_run(self):
        self._refresh_summary()
        self.view_var.set(_("View: last run"))
        self._set_log(_("Reading the journal…"))

        def work():
            _ok, text = schedule_manager.journal_last_run()
            self._ui(lambda: self._set_log(text))

        threading.Thread(target=work, daemon=True).start()

    def _pick_date(self):
        date_str = None
        if _ZENITY:
            date_str = _zenity_run(["--calendar", "--date-format=%Y-%m-%d",
                                    "--title=" + _("Pick a date"),
                                    "--text=" + _("Log of the scheduled run for that day:")])
        else:
            date_str = simpledialog.askstring(
                _("Pick a date"), _("Date (YYYY-MM-DD):"), parent=self)
        if not date_str:
            return
        self.view_var.set(_("View: {d}").format(d=date_str))
        self._set_log(_("Reading the journal…"))

        def work():
            _ok, text = schedule_manager.journal_for_date(date_str)
            self._ui(lambda: self._set_log(text))

        threading.Thread(target=work, daemon=True).start()


# ============================================================
#  Connexion à Proton (authentification par navigateur)
# ============================================================
class ProtonLoginDialog(tk.Toplevel):
    """Dialogue de connexion Proton. Lance `proton-drive auth login` (auth par
    NAVIGATEUR) et diffuse sa sortie. Aucun identifiant ne transite par ce
    logiciel : mot de passe et 2FA se saisissent dans le navigateur, côté Proton.
    On n'affiche que l'URL de secours (si le navigateur ne s'ouvre pas) et le
    message de succès."""

    def __init__(self, parent, on_done=None, steps=None):
        super().__init__(parent)
        install_ui_pump(self)                # canal fil-secondaire → fil principal
        self.parent = parent
        self.on_done = on_done
        # Étapes : [(nom affiché, commande)], lancées l'une après l'autre ; un
        # échec arrête la suite. Par défaut, la seule connexion du CLI. Avec la
        # synchro deux sens, la sonde d'événements a sa propre connexion (et,
        # connectée au mauvais compte, une déconnexion d'abord).
        self._steps = list(steps) if steps else [
            (_("Proton Drive CLI"), realtime_manager.auth_login_command())]
        self._step = 0
        self._proc = None
        self._alive = True
        self._url = None
        self.title(_("Sign in to Proton"))
        # Sans saut : cachée pendant la construction, puis taille ET position
        # posées ensemble, un seul affichage, et le grab APRÈS l'affichage.
        self.withdraw()
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._build()
        self._place()
        self.deiconify()
        _safe_grab(self)
        self._start_login()

    def _place(self):
        """Taille tirée du contenu (le texte des deux connexions l'allonge),
        plafonnée à 90 % de l'écran, et position bornée aux deux bouts pour
        rester entièrement visible. L'état et « Fermer » sont placés AVANT la
        zone de sortie : à court de place, c'est elle qui rétrécit, jamais eux.
        Une taille fixe les a fait disparaître sous le texte ajouté."""
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(max(640, self.winfo_reqwidth()), int(sw * 0.95))
        h = min(self.winfo_reqheight(), int(sh * 0.90))
        try:
            px = self.parent.winfo_rootx() + (self.parent.winfo_width() - w) // 2
            py = self.parent.winfo_rooty() + (self.parent.winfo_height() - h) // 2
        except tk.TclError:
            px, py = (sw - w) // 2, (sh - h) // 2
        x = max(0, min(px, sw - w))
        y = max(0, min(py, sh - h))
        self.minsize(min(520, w), min(300, h))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _build(self):
        top = ttk.Frame(self, padding=10)
        top.pack(side="top", fill="x")
        ttk.Label(top, justify="left", wraplength=600, text=_(
            "A browser window will open for you to sign in to Proton "
            "(password and 2FA stay in the browser — never handled here).\n"
            "Keep this window open until it confirms success.")).pack(anchor="w")
        # Une connexion de la sonde : dire pourquoi Proton redemande les
        # identifiants (validé : « cela peut être déroutant »).
        if any(cmd and cmd[-1] == "login"
               and os.path.basename(cmd[0]) == "proton-sync-events"
               for _n, cmd in self._steps):
            ttk.Label(top, justify="left", wraplength=600,
                      text=TWO_SIGN_INS_TEXT()).pack(anchor="w", pady=(6, 0))

        # URL de secours (copiable) si le navigateur ne s'ouvre pas seul.
        urow = ttk.Frame(self, padding=(10, 0))
        urow.pack(side="top", fill="x")
        self.url_var = tk.StringVar(value="")
        self.url_entry = ttk.Entry(urow, textvariable=self.url_var, state="readonly")
        self.url_entry.pack(side="left", fill="x", expand=True)
        self.copy_btn = ttk.Button(urow, text=_("📋 Copy URL"),
                                   command=self._copy_url, state="disabled")
        self.copy_btn.pack(side="left", padx=(6, 0))

        # Le bas d'abord (« Fermer », puis l'état) : emballés avant la sortie,
        # ils gardent leur place quand la fenêtre manque de hauteur.
        self.close_btn = ttk.Button(self, text=_("Close"), command=self._close)
        self.close_btn.pack(side="bottom", pady=8)

        self.status_var = tk.StringVar(value=_("Starting sign-in…"))
        ttk.Label(self, textvariable=self.status_var,
                  font=("", 10, "bold")).pack(side="bottom", anchor="w", padx=10)

        # Sortie du CLI : elle prend ce qui reste.
        body = ttk.LabelFrame(self, text=_("Sign-in progress"), padding=6)
        body.pack(side="top", fill="both", expand=True, padx=10, pady=6)
        self.out = tk.Text(body, wrap="word", height=8, font=("monospace", 9),
                           state="disabled")
        self.out.pack(fill="both", expand=True)

    def _copy_url(self):
        if self._url:
            self.clipboard_clear()
            self.clipboard_append(self._url)

    def _append(self, text):
        if not self.winfo_exists():
            return
        self.out.configure(state="normal")
        self.out.insert("end", text)
        self.out.see("end")
        self.out.configure(state="disabled")
        # Repérer l'URL de secours pour la rendre copiable.
        if "http" in text and self._url is None:
            for tok in text.split():
                if tok.startswith("http"):
                    self._url = tok
                    self.url_var.set(tok)
                    self.copy_btn.config(state="normal")
                    break

    def _set_status(self, text):
        if self.winfo_exists():
            self.status_var.set(text)

    def _start_login(self):
        name, cmd = self._steps[self._step]
        if len(self._steps) > 1:
            self._set_status(_("Step {i} of {n}: {s}…").format(
                i=self._step + 1, n=len(self._steps), s=name))
            self._append("── " + name + " ──\n")
        # Nouvelle étape : nouvelle URL de secours possible.
        self._url = None
        self.url_var.set("")
        self.copy_btn.config(state="disabled")
        try:
            if not cmd:
                raise FileNotFoundError
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1)
        except (FileNotFoundError, OSError):
            self._append(_("[{s}: program not found]\n").format(s=name))
            self._set_status(_("❌ {s} not found — check its path.").format(s=name))
            if self.on_done:
                try:
                    self.on_done()
                except Exception:
                    pass
            return
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        proc = self._proc
        if proc is None:
            return
        try:
            for line in proc.stdout:
                if not self._alive:
                    break
                self._ui(lambda l=line: self._append(l))
        except Exception:
            pass
        code = proc.wait()
        self._ui(lambda c=code: self._finished(c))

    def _finished(self, code):
        if not self.winfo_exists():
            return
        if code == 0 and self._alive and self._step + 1 < len(self._steps):
            self._step += 1
            self._start_login()
            return
        if code == 0:
            self._set_status(_("✓ Connected to Proton."))
        elif len(self._steps) > 1:
            self._set_status(_("❌ {s}: sign-in failed (code {c}).").format(
                s=self._steps[self._step][0], c=code))
        else:
            self._set_status(_("❌ Sign-in failed (code {c}).").format(c=code))
        if self.on_done:
            try:
                self.on_done()
            except Exception:
                pass

    def _close(self):
        self._alive = False
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass
        if self.on_done:
            try:
                self.on_done()
            except Exception:
                pass
        self.destroy()


# ============================================================
#  Fenêtre de gestion du temps réel (démons systemd --user)
# ============================================================
class RealtimeDialog(tk.Toplevel):
    """Fenêtre de pilotage du temps réel pour le fichier de mappings actif.

    Cinq sections : (1) démons de la machine locale (installer/démarrer/arrêter),
    (2) délai de debounce/cycle, (3) push des mappings vers le NAS + indicateur de
    dérive, (4) observation du watcher NAS (lecture seule, pas de SSH), (5) nettoyage
    des files de marqueurs. Le watcher NAS est géré SUR le NAS (son propre systemd) ;
    ici on ne fait que l'observer via la file NFS.
    """

    # Couleurs reprises de la palette des dialogues stylisés.
    C_OK = "#1a9e57"
    C_WARN = "#e8a200"
    C_ERR = "#d2294b"
    C_MUTED = "#555577"

    def __init__(self, parent, mappings_path):
        super().__init__(parent)
        install_ui_pump(self)                # canal fil-secondaire → fil principal
        self.parent = parent
        self.mappings_path = mappings_path
        # Titre basé sur le fichier RÉELLEMENT surveillé par les services (celui
        # des unités installées), pas sur le fichier ouvert dans l'éditeur — la
        # fenêtre parle de la surveillance en cours. Nom de base seul (sans le
        # chemin). Fallback sur le fichier courant si aucun service n'est installé.
        watched = realtime_manager.read_units_mappings_path() or mappings_path
        self.title(_("Real-time — watching {f}").format(
            f=os.path.basename(watched)))
        # Taille relative à l'écran, centrée — s'adapte aux deux postes (l'un en
        # pleine résolution, l'autre en résolution réduite / texte agrandi) sans
        # qu'une taille fixe convienne mal à l'un ou à l'autre. Plafonnée pour ne
        # pas devenir démesurée sur un très grand moniteur.
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        w = min(int(sw * 0.86), 1500)
        h = min(int(sh * 0.92), 1100)
        x = max((sw - w) // 2, 0)
        y = max((sh - h) // 2 - 10, 0)
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(900, 540)
        self.transient(parent)
        _safe_grab(self)

        self._alive = True
        self._auto_after = None
        self._delays_seen = False  # spinboxes renseignées une seule fois (pas d'écrasement)
        self._tail_proc = None     # processus journalctl -f
        self._tail_thread = None
        # Toutes les lignes brutes reçues (pour pouvoir re-filtrer quand on
        # (dé)coche « Détaillée » sans relire journalctl). Cap élevé : on garde
        # beaucoup d'historique pour remonter loin, avec purge du plus ancien.
        self._event_lines = []
        self._EVENT_MAX = 5000
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build()
        self._refresh()           # premier affichage immédiat
        self._schedule_tick()     # rafraîchissement périodique non bloquant
        self._start_tail()        # suivi en direct du journal des démons

    # ---------- Construction ----------
    def _build(self):
        # Bouton Fermer réservé EN PREMIER (bas) pour ne jamais être tronqué.
        ttk.Button(self, text=_("Close"), command=self._on_close).pack(side="bottom", pady=8)

        # Deux colonnes ajustables (poignée déplaçable) :
        #   gauche  = formulaire (défilant verticalement, pour ne jamais déborder
        #             hors écran, utile quand le texte est agrandi),
        #   droite  = journal des événements, sur toute la hauteur, toujours visible.
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(side="top", fill="both", expand=True, padx=8, pady=(8, 0))

        # --- Colonne gauche : formulaire défilant ---
        left = ttk.Frame(paned)
        # Largeur calée pour loger les boutons de la section 1 sans les comprimer,
        # mais sans excès : tout l'espace au-delà va au journal (élastique) grâce
        # au poids du PanedWindow. Position exacte du séparateur -> _init_sash.
        self._form_canvas = tk.Canvas(left, highlightthickness=0, width=520, height=560)
        yscroll = ttk.Scrollbar(left, orient="vertical", command=self._form_canvas.yview)
        self._form_canvas.configure(yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y")
        self._form_canvas.pack(side="left", fill="both", expand=True)
        form = ttk.Frame(self._form_canvas)
        self._form = form
        self._form_win = self._form_canvas.create_window((0, 0), window=form, anchor="nw")
        # La zone défilable suit la hauteur du formulaire ; la largeur interne est
        # calée sur celle du canvas pour que les sections remplissent la colonne.
        form.bind("<Configure>", lambda e: self._form_canvas.configure(
            scrollregion=self._form_canvas.bbox("all")))
        self._form_canvas.bind("<Configure>", lambda e: self._form_canvas.itemconfigure(
            self._form_win, width=e.width))

        WL = 440  # longueur d'enroulement des textes d'aide (colonne ~520 px)

        # État global.
        state_frame = ttk.LabelFrame(form, text=_("Current state"), padding=10)
        state_frame.pack(side="top", fill="x", padx=10, pady=(10, 6))
        self.state_text = tk.StringVar(value=_("Reading…"))
        ttk.Label(state_frame, textvariable=self.state_text, justify="left",
                  font=("monospace", 9)).pack(anchor="w")

        # Section 1 — Démons de la machine locale.
        d = ttk.LabelFrame(form, text=_("1) Local machine daemons (watcher + consumer)"),
                           padding=10)
        d.pack(side="top", fill="x", padx=10, pady=6)
        self.daemon_note = tk.StringVar(value="")
        self._daemon_note_label = ttk.Label(d, textvariable=self.daemon_note,
                                            foreground=self.C_WARN, wraplength=WL,
                                            justify="left")
        # Packé dynamiquement seulement s'il y a un avertissement (voir
        # _apply_status), pour ne pas réserver une ligne vide le reste du temps.
        drow1 = ttk.Frame(d); drow1.pack(anchor="w", fill="x", pady=2)
        self._daemon_first_row = drow1
        ttk.Button(drow1, text=_("💾 Install / Update"),
                   command=self.on_install).pack(side="left", padx=2)
        self.start_btn = ttk.Button(drow1, text=_("▶ Start"), command=self.on_start)
        self.start_btn.pack(side="left", padx=2)
        self.stop_btn = ttk.Button(drow1, text=_("⏹ Stop"), command=self.on_stop)
        self.stop_btn.pack(side="left", padx=2)
        drow2 = ttk.Frame(d); drow2.pack(anchor="w", fill="x", pady=2)
        ttk.Button(drow2, text=_("🔄 Restart"), command=self.on_restart).pack(side="left", padx=2)
        ttk.Button(drow2, text=_("🚫 Disable autostart"),
                   command=self.on_disable).pack(side="left", padx=2)
        ttk.Button(drow2, text=_("🔃 Refresh state"), command=self._refresh).pack(side="left", padx=2)

        # Section 2 — Délai (debounce / cycle).
        c = ttk.LabelFrame(form, text=_("2) Consumer delays"), padding=10)
        c.pack(side="top", fill="x", padx=10, pady=6)
        crow = ttk.Frame(c); crow.pack(anchor="w", fill="x", pady=2)
        ttk.Label(crow, text=_("Debounce: ")).pack(side="left")
        self.debounce_var = tk.IntVar(value=30)
        ttk.Spinbox(crow, from_=1, to=300, width=5,
                    textvariable=self.debounce_var).pack(side="left")
        ttk.Label(crow, text=_(" s     Cycle: ")).pack(side="left")
        self.cycle_var = tk.IntVar(value=30)
        ttk.Spinbox(crow, from_=1, to=120, width=5,
                    textvariable=self.cycle_var).pack(side="left")
        ttk.Label(crow, text=" s   ").pack(side="left")
        ttk.Button(crow, text=_("💾 Apply"), command=self.on_apply_delays).pack(side="left", padx=6)
        ttk.Label(c, text=_("The debounce groups bursts of writes before starting the engine; "
                          "the cycle is the polling rhythm of the queues. "
                          "Applied live, at the next cycle."),
                  foreground=self.C_MUTED, wraplength=WL, justify="left").pack(anchor="w", pady=(4, 0))

        # Mode local seul (réglage persistant, voir Configuration…) : les sections
        # NAS (3 et 4) n'ont pas leur place — les masquer plutôt que les griser,
        # avec une ligne d'explication à la place.
        nas_on = (appconfig.nas_enabled() if _HAS_CONFIG else True)

        # Section 3 — Mappings -> NAS + dérive.
        if nas_on:
            v = ttk.LabelFrame(form, text=_("3) Mappings push to the NAS"), padding=10)
            v.pack(side="top", fill="x", padx=10, pady=6)
            self.drift_var = tk.StringVar(value="")
            self.drift_label = ttk.Label(v, textvariable=self.drift_var, font=("", 10, "bold"))
            self.drift_label.pack(anchor="w", pady=(0, 4))
            self.pushed_var = tk.StringVar(value="")
            ttk.Label(v, textvariable=self.pushed_var, foreground=self.C_MUTED).pack(anchor="w")
            self.push_btn = ttk.Button(v, text=_("⬆ Push mappings to the NAS"),
                                       command=self.on_push)
            self.push_btn.pack(anchor="w", pady=(6, 0))
            ttk.Label(v, text=_("The NAS watcher reads this copy to watch the NAS sources; "
                              "the push also happens automatically on every save."),
                      foreground=self.C_MUTED, wraplength=WL, justify="left").pack(anchor="w", pady=(4, 0))
        else:
            self.drift_var = tk.StringVar(value="")
            self.pushed_var = tk.StringVar(value="")
            # Widget réel mais JAMAIS affiché (pas de .pack) : _apply_status()
            # configure sa couleur sans condition — le créer ici évite un crash
            # en mode local seul plutôt que d'éparpiller des gardes dans
            # _apply_status pour un widget qui, de toute façon, ne sert à rien
            # tant que le NAS est désactivé.
            self.drift_label = ttk.Label(form, textvariable=self.drift_var)

        # Section 4 — Watcher NAS (observation).
        if nas_on:
            n = ttk.LabelFrame(form, text=_("4) NAS watcher (observation)"), padding=10)
            n.pack(side="top", fill="x", padx=10, pady=6)
            self.nas_var = tk.StringVar(value="")
            self.nas_label = ttk.Label(n, textvariable=self.nas_var, font=("", 10, "bold"))
            self.nas_label.pack(anchor="w")
            ttk.Label(n, text=_("The NAS watcher runs on the NAS (its own systemd) and stays "
                              "active on its own. The GUI does not control it: it observes its "
                              "activity through the NFS queue."),
                      foreground=self.C_MUTED, wraplength=WL, justify="left").pack(anchor="w", pady=(4, 0))
            # Écart de scripts NAS (déploiement en attente) — même champ que le
            # systray (nas_scripts_stale). Packé dynamiquement par _apply_status :
            # visible seulement quand un push de scripts est requis.
            self.nas_scripts_var = tk.StringVar(value="")
            self.nas_scripts_label = ttk.Label(n, textvariable=self.nas_scripts_var,
                                                font=("", 10, "bold"),
                                                foreground=self.C_WARN,
                                                wraplength=WL, justify="left")
        else:
            self.nas_var = tk.StringVar(value="")
            # Même besoin que drift_label : _apply_status() configure sa couleur
            # sans condition -> widget réel mais jamais affiché.
            self.nas_label = ttk.Label(form, textvariable=self.nas_var)
            # Idem pour l'alerte de scripts NAS : widget réel jamais affiché en
            # mode local (nas_scripts_stale y est toujours False).
            self.nas_scripts_var = tk.StringVar(value="")
            self.nas_scripts_label = ttk.Label(form, textvariable=self.nas_scripts_var)
            no_nas = ttk.LabelFrame(form, text=_("3-4) NAS features"), padding=10)
            no_nas.pack(side="top", fill="x", padx=10, pady=6)
            ttk.Label(no_nas, text=_("Local-only mode is active (see Configuration…): "
                              "no NAS mapping push, no NAS watcher to observe."),
                      foreground=self.C_MUTED, wraplength=WL, justify="left").pack(anchor="w")

        # Section 5 — Files de marqueurs.
        q = ttk.LabelFrame(form, text=_("5) Marker queues"), padding=10)
        q.pack(side="top", fill="x", padx=10, pady=6)
        self.queue_var = tk.StringVar(value="")
        ttk.Label(q, textvariable=self.queue_var, font=("monospace", 9)).pack(anchor="w")
        self.clean_btn = ttk.Button(q, text=_("🧹 Clear the queues"),
                                    command=self.on_clean)
        self.clean_btn.pack(anchor="w", pady=(6, 0))
        ttk.Label(q, text=_("Clears the pending markers (local + NAS). Useful for a fresh "
                          "start; changes not yet processed will be forgotten."),
                  foreground=self.C_MUTED, wraplength=WL, justify="left").pack(anchor="w", pady=(4, 0))

        # Linger (lecture seule + rappel commande).
        lf = ttk.LabelFrame(form, text=_("Linger (persistence outside the session)"), padding=10)
        lf.pack(side="top", fill="x", padx=10, pady=6)
        self.linger_text = tk.StringVar(value="")
        ttk.Label(lf, textvariable=self.linger_text, justify="left",
                  wraplength=WL).pack(anchor="w")
        self.linger_cmd_row = ttk.Frame(lf)
        self.linger_cmd_var = tk.StringVar(value="")
        self.linger_cmd_entry = ttk.Entry(self.linger_cmd_row,
                                          textvariable=self.linger_cmd_var,
                                          font=("monospace", 9), state="readonly")
        self.linger_cmd_entry.pack(side="left", fill="x", expand=True)
        ttk.Button(self.linger_cmd_row, text=_("📋 Copy"),
                   command=self._copy_linger_cmd).pack(side="left", padx=(6, 0))

        paned.add(left, weight=0)   # le formulaire garde sa largeur (ne s'étire pas)

        # --- Colonne droite : journal des événements, pleine hauteur ---
        ev = ttk.LabelFrame(paned, text=_("Real-time events (daemon logs)"), padding=6)
        ev_bar = ttk.Frame(ev)
        ev_bar.pack(side="top", fill="x", pady=(0, 4))
        self.autoscroll_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(ev_bar, text=_("Auto-scroll"),
                        variable=self.autoscroll_var).pack(side="left")
        # « Détaillée » : filtre d'AFFICHAGE (ne change pas ce que les démons
        # journalisent). Décochée (défaut) = vue épurée centrée sur ce qui se
        # synchronise (lignes « → synchro : <dossier> », leur résultat, et les
        # événements notables) ; le bruit fin des watchers (ADD/DEL de marqueurs)
        # est masqué. Cochée = tout le détail. Re-filtre l'historique déjà affiché.
        self.detailed_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(ev_bar, text=_("Detailed"),
                        variable=self.detailed_var,
                        command=self._reapply_event_filter).pack(side="left", padx=(12, 0))
        ttk.Button(ev_bar, text=_("🧹 Clear"), command=self._clear_events).pack(side="right")
        # Text + scrollbars verticale ET horizontale : wrap="none" garde une ligne
        # par événement (alignement des horodatages), et la scrollbar horizontale
        # permet de lire les très longs chemins sans troncature.
        ev_body = ttk.Frame(ev)
        ev_body.pack(side="top", fill="both", expand=True)
        self.events = tk.Text(ev_body, width=46, wrap="none",
                              font=("monospace", 9), state="disabled")
        ev_vsb = ttk.Scrollbar(ev_body, orient="vertical", command=self.events.yview)
        ev_hsb = ttk.Scrollbar(ev_body, orient="horizontal", command=self.events.xview)
        self.events.configure(yscrollcommand=ev_vsb.set, xscrollcommand=ev_hsb.set)
        self.events.grid(row=0, column=0, sticky="nsew")
        ev_vsb.grid(row=0, column=1, sticky="ns")
        ev_hsb.grid(row=1, column=0, sticky="ew")
        ev_body.rowconfigure(0, weight=1)
        ev_body.columnconfigure(0, weight=1)
        paned.add(ev, weight=1)     # le journal absorbe tout l'espace disponible

        # Position initiale du séparateur : formulaire à largeur raisonnable
        # (≤ 400 px et ≤ 42 % de la fenêtre), le reste au journal.
        self._paned = paned
        self.after(80, self._init_sash)

        # Molette de souris pour le formulaire de gauche (Linux : Button-4/5).
        self._bind_wheel_to_form()

    def _init_sash(self):
        """Cale la position initiale du séparateur : formulaire à ~520 px (assez
        pour les boutons), le reste au journal, en garantissant au journal au
        moins 360 px. Sur un petit écran la fenêtre est plus étroite,
        donc le formulaire se réduit un peu mais le journal reste utilisable. On
        réessaie tant que le PanedWindow n'a pas encore sa taille réelle."""
        try:
            total = self._paned.winfo_width()
            if total <= 1:
                self.after(80, self._init_sash)
                return
            form_w = min(520, total - 360)
            self._paned.sashpos(0, form_w)
        except Exception:
            pass

    def _bind_wheel_to_form(self):
        """Active la molette sur toute la colonne gauche (canvas + descendants),
        sans gêner le défilement propre de la zone d'événements (à droite)."""
        def _wheel(event):
            if getattr(event, "num", 0) == 4:
                self._form_canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", 0) == 5:
                self._form_canvas.yview_scroll(1, "units")
            elif getattr(event, "delta", 0):
                self._form_canvas.yview_scroll(int(-event.delta / 120), "units")
            return "break"

        def _bind(w):
            w.bind("<Button-4>", _wheel)
            w.bind("<Button-5>", _wheel)
            w.bind("<MouseWheel>", _wheel)
            for child in w.winfo_children():
                _bind(child)

        _bind(self._form_canvas)
        _bind(self._form)

    def _copy_linger_cmd(self):
        cmd = self.linger_cmd_var.get()
        if cmd:
            self.clipboard_clear()
            self.clipboard_append(cmd)

    # ---------- Événements temps réel (suivi du journal) ----------
    def _start_tail(self):
        """Lance « journalctl --user -f » sur les deux démons et déverse les
        lignes dans la zone d'événements, via un thread (sans figer l'UI)."""
        try:
            self._tail_proc = subprocess.Popen(
                realtime_manager.journal_follow_command(),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1)
        except FileNotFoundError:
            self._append_event("[journalctl introuvable — suivi indisponible]\n")
            self._tail_proc = None
            return
        self._tail_thread = threading.Thread(target=self._tail_reader, daemon=True)
        self._tail_thread.start()

    def _tail_reader(self):
        proc = self._tail_proc
        if proc is None:
            return
        try:
            for line in proc.stdout:
                if not self._alive:
                    break
                self._ui(lambda l=line: self._append_event(l))
        except Exception:
            pass

    def _append_event(self, text):
        if not self._alive or not self.winfo_exists():
            return
        # Mémoriser la ligne brute (pour re-filtrage), avec purge du plus ancien.
        self._event_lines.append(text)
        if len(self._event_lines) > self._EVENT_MAX:
            del self._event_lines[:len(self._event_lines) - self._EVENT_MAX]
        # N'afficher que si elle passe le filtre courant (Détaillée ou épuré).
        if not self._event_visible(text):
            return
        self.events.configure(state="normal")
        self.events.insert("end", text)
        if self.autoscroll_var.get():
            self.events.see("end")
        self.events.configure(state="disabled")

    def _event_visible(self, line):
        """Décide si une ligne de journal s'affiche dans le mode courant.
        Détaillée cochée -> tout. Décochée (épuré) -> on garde ce qui renseigne
        sur CE QUI SE SYNCHRONISE (« → synchro : <dossier> », résultats, erreurs)
        et les événements notables ; on masque le bruit fin des watchers (ADD/DEL
        de marqueurs) et les lignes systemd techniques."""
        if self.detailed_var.get():
            return True
        s = line.strip()
        if not s:
            return False
        # Bruit masqué en mode épuré : marqueurs ADD/DEL des watchers, et lignes
        # techniques de systemd (Started/Stopped/Consumed…).
        if ("-> marqueur sur" in s or "-> marker on" in s
                or s.startswith("ADD ") or s.startswith("DEL ")):
            return False
        if ("proton-consume.service" in s or "proton-watch.service" in s
                or "proton-nas-watch.service" in s):
            return False
        # Gardé en mode épuré : ce qui montre l'activité de synchro utile.
        keep_markers = ("→ synchro", "→ sync", "✓ ok", "✗", "❌", "⛔", "⚠",
                        "🚫", "⏳", "🔓", "⊘",
                        "[account-changed]", "[auth-failed]",
                        # messages d'état notables du démon
                        "démarré", "daemon started", "Surveillance", "watching",
                        "rattrapage", "catch", "session", "verrou", "lock",
                        "compte", "account", "prêt", "ready",
                        # fin de passage (dédoublement du message de reprise) :
                        # « ✓ Passage terminé » / « ✓ Pass finished » — n'est pas
                        # capté par « ✓ ok », d'où l'ajout explicite.
                        "Passage terminé", "Pass finished", "Durchlauf beendet",
                        "Pasada finalizada", "Passaggio completato",
                        "Passagem concluída",
                        # La relève des mappings bidirectionnels : son en-tête
                        # (et ses lignes de pause ou de reprise, toutes en ⇄),
                        # ce qu'elle a fait, et ce que le consommateur relaie de
                        # ses lectures complètes et des dossiers Proton disparus.
                        # Sans eux, les transferts du deux sens n'apparaissaient
                        # qu'en vue « Détaillée » (constaté en production).
                        "[download]", "[restore]", "[trash]",
                        "\u2705", "\U0001f5d1", "[full-listing]",
                        "[destination-")
        # ⇄ ne compte qu'en tête du message (après l'heure) : un dossier peut
        # porter ce caractère dans son nom (« MINT ⇄ Proton »), et toute ligne
        # qui le citait passait le filtre (constaté en production).
        if re.match(r"(\[\d{2}:\d{2}:\d{2}\]\s*)?\u21c4", s):
            return True
        return any(m in s for m in keep_markers)

    def _reapply_event_filter(self):
        """Reconstruit l'affichage depuis le buffer selon le mode courant
        (appelé quand on (dé)coche « Détaillée »)."""
        if not self._alive or not self.winfo_exists():
            return
        self.events.configure(state="normal")
        self.events.delete("1.0", "end")
        visible = [l for l in self._event_lines if self._event_visible(l)]
        if visible:
            self.events.insert("end", "".join(visible))
        if self.autoscroll_var.get():
            self.events.see("end")
        self.events.configure(state="disabled")

    def _clear_events(self):
        self._event_lines = []
        self.events.configure(state="normal")
        self.events.delete("1.0", "end")
        self.events.configure(state="disabled")

    # ---------- Rafraîchissement ----------
    def _refresh(self):
        """Relevé immédiat après une action, NON bloquant : le status() (systemctl
        + NFS) part dans un worker et est appliqué sur le fil Tk via self._ui —
        comme le _tick périodique. La sonde TCP borne déjà le cas « serveur muet » ;
        ceci couvre le cas « serveur qui répond mais dont l'I/O NFS se bloque »,
        qui figerait sinon l'interface."""
        def work():
            try:
                st = realtime_manager.status(self.mappings_path)
            except Exception:
                st = None
            if self._alive:
                self._ui(lambda: self._apply_refresh(st))
        threading.Thread(target=work, daemon=True).start()

    def _apply_refresh(self, st):
        if not self._alive or not self.winfo_exists():
            return
        if st is not None:
            self._apply_status(st)

    # ---------- Rafraîchissement automatique (non bloquant) ----------
    REFRESH_MS = 3000  # cadence du rafraîchissement périodique

    def _schedule_tick(self):
        if not self._alive:
            return
        self._auto_after = self.after(self.REFRESH_MS, self._tick)

    def _tick(self):
        if not self._alive:
            return
        # Le relevé (systemctl + NFS) est fait dans un thread de fond pour ne
        # jamais figer l'interface, puis appliqué sur le thread Tk via after(0).
        def work():
            try:
                st = realtime_manager.status(self.mappings_path)
            except Exception:
                st = None
            if self._alive:
                self._ui(lambda: self._after_tick(st))
        threading.Thread(target=work, daemon=True).start()

    def _after_tick(self, st):
        if not self._alive or not self.winfo_exists():
            return
        if st is not None:
            self._apply_status(st)
        self._schedule_tick()  # reprogrammer le prochain cycle (pas d'empilement)

    def _on_close(self):
        # Stoppe le minuteur AVANT de détruire la fenêtre, pour ne pas exécuter
        # un rafraîchissement sur des widgets détruits.
        self._alive = False
        if self._auto_after is not None:
            try:
                self.after_cancel(self._auto_after)
            except Exception:
                pass
            self._auto_after = None
        # Couper le suivi du journal (le thread lecteur sortira sur EOF).
        if self._tail_proc is not None:
            try:
                self._tail_proc.terminate()
            except Exception:
                pass
            self._tail_proc = None
        self.destroy()

    def _apply_status(self, st):
        # Bloc d'état.
        lines = []
        if not st["scripts_present"]:
            lines.append(_("⚠ Daemon scripts not found in ~/Logiciels/Proton-drive/"))
        lines.append(_("Services installed : {v}").format(v=_("yes") if st['units_exist'] else _("no")))
        # Fichier de mappings GRAVÉ dans les unités (celui que les démons
        # suivent réellement) — affiché en permanence, comme en planification.
        ump = st["units_mappings_path"]
        lines.append(_("Services' file     : {v}").format(
            v=os.path.basename(ump) if ump else "—"))
        lines.append(_("Local watcher      : {v}").format(v=_("active") if st['watch_active'] else _("stopped")))
        lines.append(_("Consumer           : {v}").format(v=_("active") if st['consume_active'] else _("stopped")))
        lines.append(_("Debounce / cycle   : {d} s / {c} s").format(d=st['debounce_seconds'], c=st['cycle_seconds']))
        opt = _("active") if st["linger"] else _("inactive")
        lines.append(_("Linger             : {v}").format(v=opt))
        self.state_text.set("\n".join(lines))

        # Note si les services visent un AUTRE fichier de mappings que l'actif.
        # Ton INFORMATIF (pas alarmant) : c'est une situation normale quand on
        # édite un second fichier (ex. après un transfert de mapping) — les
        # services continuent de fonctionner sur leur fichier ; il suffit de
        # cliquer « Installer / Mettre à jour » pour les faire basculer.
        if st["units_exist"] and ump and os.path.normpath(ump) != os.path.normpath(self.mappings_path):
            self.daemon_note.set(
                _("ℹ The background services currently watch this file: {f} "
                "(not the one open in the editor).").format(f=os.path.basename(ump)))
            self._daemon_note_label.pack(anchor="w", pady=(0, 6),
                                         before=self._daemon_first_row)
        else:
            self.daemon_note.set("")
            self._daemon_note_label.pack_forget()

        # Boutons démarrer/arrêter selon l'état.
        running = st["watch_active"] or st["consume_active"]
        self.start_btn.config(state="normal" if (st["units_exist"] and not running) else "disabled")
        self.stop_btn.config(state="normal" if running else "disabled")

        # Délais : renseigner les spinboxes UNE SEULE FOIS (au premier affichage).
        # Sinon un rafraîchissement automatique remettrait la valeur du disque
        # pendant que l'utilisateur modifie le champ.
        if not self._delays_seen:
            self.debounce_var.set(int(st["debounce_seconds"]))
            self.cycle_var.set(int(st["cycle_seconds"]))
            self._delays_seen = True

        # Dérive (section 3).
        drift = st["drift"]
        mapping = {
            "synced":          (self.C_OK,   _("🟢 Up to date on the NAS")),
            "local_newer":     (self.C_WARN, _("🟠 Local modified — push to the NAS")),
            "nas_missing":     (self.C_WARN, _("🟠 Never pushed to the NAS")),
            "nas_unreachable": (self.C_ERR,  _("🔴 NAS unreachable")),
        }
        color, label = mapping.get(drift["state"], (self.C_MUTED, drift["state"]))
        self.drift_var.set(label)
        self.drift_label.config(foreground=color)
        if drift.get("pushed_at"):
            self.pushed_var.set(_("Last push: {t}").format(t=drift["pushed_at"]))
        else:
            self.pushed_var.set("")

        # Observation NAS (section 4) — trois états distincts :
        #   A. pas de NAS voulu (nas_enabled=False) : neutre, informatif ;
        #   B. NAS voulu et joignable : vert ;
        #   C. NAS voulu mais absent : rouge, orienté action.
        nas = st["nas"]
        nas_wanted = (appconfig.nas_enabled() if _HAS_CONFIG else True)
        if not nas_wanted:
            self.nas_var.set(_("⚪ Local mode — no NAS configured."))
            self.nas_label.config(foreground=self.C_MUTED)
        elif not nas["reachable"]:
            self.nas_var.set(_("🔴 NAS configured but unreachable — please check."))
            self.nas_label.config(foreground=self.C_ERR)
        else:
            if nas["last_activity"]:
                self.nas_var.set(_("🟢 NAS reachable — last activity {t} ago").format(t=nas["last_activity"]))
            else:
                self.nas_var.set(_("🟢 NAS reachable — no pending marker"))
            self.nas_label.config(foreground=self.C_OK)

        # Écart de scripts NAS (déploiement en attente) : MÊME champ que le systray
        # (nas_scripts_stale, écrit par le consumer). Affiché seulement si présent,
        # et pointe vers l'action à faire. pack/pack_forget idempotents.
        if st.get("nas_scripts_stale"):
            self.nas_scripts_var.set(_("⚠ NAS scripts out of date — run "
                                       "Install / Update to push them, then restart "
                                       "the NAS watcher."))
            self.nas_scripts_label.config(foreground=self.C_WARN)
            self.nas_scripts_label.pack(anchor="w", pady=(4, 0))
        else:
            self.nas_scripts_var.set("")
            self.nas_scripts_label.pack_forget()

        # Files (section 5).
        q = st["queues"]
        nas_part = f"{q['nas']}" if q["nas_reachable"] else _("— (NAS unreachable)")
        self.queue_var.set(_("Local: {n} marker(s)    NAS ({u}): {p}")
                           .format(n=q["local"], u=q["user"], p=nas_part))

        # Linger.
        if st["linger"]:
            self.linger_text.set(_("✅ Linger active — the daemons survive "
                                 "logout and reboots."))
            self.linger_cmd_row.pack_forget()
            self.linger_cmd_var.set("")
        else:
            self.linger_text.set(
                _("⚠ Linger inactive. Without it, the daemons only run while a "
                "session is open (they stop at logout). To keep them running "
                "continuously (admin rights, once), copy and run:"))
            self.linger_cmd_var.set(realtime_manager.linger_command())
            self.linger_cmd_row.pack(side="top", fill="x", pady=(6, 0))

    # ---------- Actions ----------
    def _warn_if_cold_cache(self):
        """Décision 3-B : avertit AVANT d'activer le temps réel SEULEMENT si aucun
        mapping n'est prêt (aucune racine subtree_complete). Un mapping n'est
        utilisable en temps réel que si tout son arbre a été analysé par un passage
        complet. Retourne True si on peut continuer, False si l'utilisateur préfère
        lancer un passage complet d'abord."""
        try:
            ready, total = realtime_manager.mappings_ready_count(self.mappings_path)
        except Exception:
            return True   # en cas de doute, ne bloque pas
        if total == 0 or ready > 0:
            return True   # au moins un mapping prêt (ou rien à juger) -> on continue
        return dlg_confirm(
            self,
            _("No mapping is ready for real-time yet: no full pass has analyzed the "
              "tree.\n\n"
              "Real-time only synchronizes folders whose entire tree has been "
              "analyzed; it never builds that analysis itself (it would freeze for "
              "hours on large folders). Until a full pass runs, real-time will hand "
              "every change over to the scheduled pass.\n\n"
              "Recommended: run a full pass first (⏰ Schedule, or the “Run sync” "
              "button) and let it finish, then enable real-time.\n\n"
              "Enable real-time anyway?"),
            title=_("No mapping ready for real-time"), kind="warning",
            ok_text=_("Enable anyway"), cancel_text=_("Cancel"))

    def on_install(self):
        if not self._warn_if_cold_cache():
            return
        # GARDE-FOU changement de FICHIER ACTIF : l'identité NAS est stable
        # (une seule queue), mais changer le fichier actif peut retirer des
        # dossiers de la surveillance — les billets en attente qui les visent
        # seront écartés (« ⊘ » au journal), rattrapables SEULEMENT en
        # rechargeant l'ancien fichier pour un passage manuel ou planifié.
        # TOUT changement demande donc confirmation, chiffres à l'appui
        # (des billets peuvent arriver à tout instant : pas d'exemption
        # « zéro billet »).
        old = realtime_manager.read_units_mappings_path()
        new = self.mappings_path
        if (old and new
                and os.path.realpath(old) != os.path.realpath(new)):
            try:
                total, uncovered = realtime_manager.pending_markers_report(new)
            except Exception:
                total, uncovered = 0, 0
            if total:
                counts = _("Pending markers: {n} — {m} of them target folders "
                           "NOT covered by the new file. Those will be "
                           "DISCARDED (“⊘” lines in the journal); they can "
                           "only be recovered by reloading the old file and "
                           "running a manual or scheduled pass."
                           ).format(n=total, m=uncovered)
            else:
                counts = _("Pending markers: none right now (new ones may "
                           "still arrive at any moment).")
            msg = _("The services currently use:\n  {old}\n"
                    "You are installing:\n  {new}\n\n{counts}").format(
                    old=os.path.basename(old), new=os.path.basename(new),
                    counts=counts)
            if not dlg_confirm(self, msg, title=_("Active mappings file change"),
                               ok_text=_("Confirm the change"),
                               cancel_text=_("Cancel (keep the current file)")):
                return
        if not confirm_cross_file_install(
                self, self.mappings_path, [running_mappings_files()[0]]):
            return
        ok, msg, cmd = realtime_manager.install_or_update_units(self.mappings_path, enable=True)
        (dlg_success if ok else dlg_error)(self, msg, title=_("Daemons"), command=cmd)
        self._refresh()

    def on_start(self):
        if not self._warn_if_cold_cache():
            return
        ok, msg = realtime_manager.start_daemons()
        (dlg_success if ok else dlg_error)(self, msg, title=_("Daemons"))
        self._refresh()

    def on_stop(self):
        ok, msg = realtime_manager.stop_daemons()
        (dlg_info if ok else dlg_error)(self, msg, title=_("Daemons"))
        self._refresh()

    def on_restart(self):
        ok, msg = realtime_manager.restart_daemons()
        (dlg_info if ok else dlg_error)(self, msg, title=_("Daemons"))
        self._refresh()

    def on_disable(self):
        if not dlg_confirm(
                self,
                _("Stop the daemons and disable their autostart?\n\n"
                "Real-time will be off until re-enabled. The scheduled nightly "
                "sync is not affected."),
                title=_("Disable real-time?"), kind="warning",
                ok_text=_("Disable"), cancel_text=_("Cancel")):
            return
        ok, msg = realtime_manager.disable_daemons()
        (dlg_info if ok else dlg_error)(self, msg, title=_("Daemons"))
        self._refresh()

    def on_apply_delays(self):
        ok, msg = realtime_manager.write_config(self.debounce_var.get(),
                                                self.cycle_var.get())
        (dlg_success if ok else dlg_error)(self, msg, title=_("Delays"))
        self._refresh()

    def on_push(self):
        # On pousse vers le NAS le fichier que les services surveillent RÉELLEMENT
        # (pas le fichier ouvert dans l'éditeur). Le watcher NAS lit cette copie ;
        # y pousser un autre fichier changerait ce qu'il surveille.
        units_path = realtime_manager.read_units_mappings_path()
        push_path = units_path or self.mappings_path
        # Garde-fou : si le fichier édité diffère du fichier des services, prévenir
        # clairement lequel sera poussé (évite de pousser le mauvais fichier par
        # mégarde).
        if (units_path and os.path.realpath(units_path)
                != os.path.realpath(self.mappings_path)):
            if not dlg_confirm(self, _("The background services watch {units} — that "
                "is the file that will be pushed to the NAS, not the one open in the "
                "editor ({open}). Push it?").format(
                units=os.path.basename(units_path),
                open=os.path.basename(self.mappings_path)),
                title=_("Push to the NAS"), kind="question",
                ok_text=_("Push"), cancel_text=_("Cancel")):
                return
        # Écriture NFS dans un worker : ne fige jamais le GUI si le montage est
        # effondré. Bouton « Pousser » désactivé le temps de la réponse.
        try:
            self.push_btn.configure(state="disabled")
        except tk.TclError:
            pass

        def work():
            ok, msg = realtime_manager.push_mappings_to_nas(push_path)
            self._ui(lambda: self._after_push(ok, msg))
        threading.Thread(target=work, daemon=True).start()

    def _after_push(self, ok, msg):
        if not self.winfo_exists():
            return
        try:
            self.push_btn.configure(state="normal")
        except tk.TclError:
            pass
        (dlg_success if ok else dlg_error)(self, msg, title=_("Push to the NAS"))
        self._refresh()

    def on_clean(self):
        # Le décompte (count_queues, NFS) part dans un worker : le dialogue de
        # confirmation s'affiche ensuite, sans jamais figer le GUI si le montage
        # est effondré. Bouton désactivé de bout en bout de l'opération.
        try:
            self.clean_btn.configure(state="disabled")
        except tk.TclError:
            pass

        def work_count():
            try:
                q = realtime_manager.count_queues(self.mappings_path)
            except Exception:
                q = None
            self._ui(lambda: self._after_count(q))
        threading.Thread(target=work_count, daemon=True).start()

    def _clean_reenable(self):
        try:
            self.clean_btn.configure(state="normal")
        except tk.TclError:
            pass

    def _after_count(self, q):
        if not self.winfo_exists():
            return
        if q is None:
            self._clean_reenable()
            return
        nas_part = f"{q['nas']}" if q["nas_reachable"] else _("NAS unreachable")
        if not dlg_confirm(
                self,
                _("Clear the pending markers?\n\n"
                "Local: {n}    NAS ({u}): {p}\n\n"
                "Changes not yet processed will be forgotten (the nightly "
                "sync remains the safety net).").format(n=q["local"], u=q["user"], p=nas_part),
                title=_("Clear the queues?"), kind="warning",
                ok_text=_("Clear"), cancel_text=_("Cancel")):
            self._clean_reenable()
            return

        def work_clean():
            ok, msg = realtime_manager.clean_queues(self.mappings_path)
            self._ui(lambda: self._after_clean(ok, msg))
        threading.Thread(target=work_clean, daemon=True).start()

    def _after_clean(self, ok, msg):
        if not self.winfo_exists():
            return
        self._clean_reenable()
        (dlg_info if ok else dlg_error)(self, msg, title=_("Queues"))
        self._refresh()


# Nom de socket Unix ABSTRAIT (Linux) — préfixe \0, propre à l'utilisateur.
# Un socket abstrait n'a pas d'entrée sur le système de fichiers : le noyau
# libère le nom à la mort du process, donc jamais de nom périmé à nettoyer
# (contrairement à un socket-fichier ou un PID-file).
_SINGLETON_ADDR = "\0proton_mapping_editor_%d" % os.getuid()


def _try_become_primary():
    """Tente de devenir l'instance PRIMAIRE. Renvoie le socket serveur si on est
    la première instance (à garder ouvert pendant toute la vie du process),
    sinon None (une autre instance tient déjà le nom)."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        srv.bind(_SINGLETON_ADDR)                # échoue si déjà lié
    except OSError:
        srv.close()
        return None
    srv.listen(5)
    return srv


def _signal_existing():
    """Demande à l'instance primaire de remonter sa fenêtre. Tolérant : renvoie
    False si la connexion échoue (instance en train de mourir)."""
    try:
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.settimeout(2.0)
        c.connect(_SINGLETON_ADDR)
        c.sendall(b"raise")
        c.close()
        return True
    except OSError:
        return False


def _start_singleton_listener(app, srv):
    """Écoute les connexions d'éventuelles 2e instances (voir main()) et remonte
    la fenêtre `app` au premier plan. Le thread écouteur ne touche JAMAIS Tk : il
    dépose un jeton dans une queue ; un scrutateur périodique (planifié sur le
    thread PRINCIPAL via app.after) la draine et remonte la fenêtre. C'est le
    seul marshaling sûr — Tk n'est pas thread-safe et after() n'est appelable que
    depuis le thread principal."""
    app._raise_q = queue.Queue()

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return                           # socket fermé : arrêt de l'app
            try:
                conn.recv(64)                    # contenu ignoré (Option X :
                                                 # on remonte, pas d'autre fichier)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
            app._raise_q.put(1)

    threading.Thread(target=loop, daemon=True).start()
    _poll_raise_requests(app)                    # démarre le scrutateur (thread principal)


def _poll_raise_requests(app):
    """Scrutateur sur le thread Tk : draine la queue et remonte la fenêtre si une
    2e instance l'a demandé. Se replanifie toutes les 200 ms."""
    drained = False
    try:
        while True:
            app._raise_q.get_nowait()
            drained = True
    except queue.Empty:
        pass
    if drained:
        _raise_to_front(app)
    try:
        app.after(200, lambda: _poll_raise_requests(app))
    except Exception:
        pass                                     # interpréteur Tk détruit


def _raise_to_front(app):
    """Remonte la fenêtre `app` au premier plan (appelé sur le thread Tk)."""
    try:
        app.deiconify()                          # au cas où minimisée
        app.lift()
        app.attributes("-topmost", True)         # force au-dessus, puis relâche
        app.after(250, lambda: app.attributes("-topmost", False))
        app.focus_force()
    except Exception:
        pass


# Fichier où l'éditeur écrit, sur demande, où en est chacun de ses fils.
TRACE_FILE = os.path.join(
    (getattr(appconfig, "DATA_DIR", None) if _HAS_CONFIG else None)
    or os.path.expanduser("~/.proton-drive-sync"), "editor-trace.txt")


def _install_trace_on_signal(path=None):
    """`kill -USR1 <pid>` (ou `pkill -USR1 -f proton_mapping_editor.py`) fait
    écrire à l'éditeur, dans TRACE_FILE, la ligne où se trouve chacun de ses
    fils — sans le fermer ni rien changer d'autre. Sert le jour où la fenêtre
    se fige : un blocage rare s'examine alors sur place, sans avoir à le
    reproduire (vécu le 14 déc. 2026 : un blocage jamais revu). Le fichier
    est remis à neuf à chaque ouverture et reste ouvert tant que l'éditeur
    tourne (faulthandler écrit directement dans son descripteur). Sans
    signal USR1 (autre système), rien n'est fait."""
    import faulthandler
    import signal
    if not hasattr(signal, "SIGUSR1"):
        return None
    path = path or TRACE_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        out = open(path, "w", encoding="utf-8")
        out.write("proton_mapping_editor pid %d, started %s\n" % (
            os.getpid(), time.strftime("%Y-%m-%d %H:%M:%S")))
        out.flush()
        faulthandler.register(signal.SIGUSR1, file=out, all_threads=True,
                              chain=False)
    except (OSError, ValueError, RuntimeError):
        return None
    return out


def main():
    # Couper IBus AVANT de créer la fenêtre : Tk ouvre son contexte de saisie
    # (XCreateIC) en attendant la réponse d'IBus, et un IBus en mauvais état
    # gèle la fenêtre entière — ni dessin, ni clic, ni fermeture (constaté le
    # 26 nov. 2026, pile figée dans _XimRead). La variable ne vaut que pour ce
    # processus et ceux qu'il lance ; on ne la touche que si elle désigne IBus.
    if "ibus" in os.environ.get("XMODIFIERS", ""):
        os.environ["XMODIFIERS"] = "@im=none"
    config_path = sys.argv[1] if len(sys.argv) > 1 else None
    # Instance unique : si une fenêtre est déjà ouverte, on lui demande de
    # remonter au premier plan et on sort (Option X : pas de 2e fenêtre ; le
    # fichier demandé est ignoré). Couvre TOUTES les voies de lancement
    # (systray icône + menu « Ouvrir », CLI, lanceur .desktop).
    srv = _try_become_primary()
    if srv is None:
        # Une instance primaire tient le nom : lui demander de remonter, puis sortir.
        if _signal_existing():
            return
        # Échec de la connexion : l'instance primaire est probablement en train de
        # mourir (elle tient encore le nom mais ne répond plus). On retente de
        # devenir primaire quelques fois avant d'abandonner, pour qu'un clic sur le
        # lanceur juste après une fermeture ne produise PAS « rien du tout ».
        for _ in range(10):
            time.sleep(0.2)
            srv = _try_become_primary()
            if srv is not None:
                break
        if srv is None:
            return   # une autre instance a bel et bien repris le nom -> on sort
    # Premier lancement : aucun fichier de réglages encore. Mesuré AVANT de
    # créer la fenêtre, puisque l'éditeur peut en écrire un dès son démarrage.
    first_run = False
    try:
        import paths as _paths
        first_run = not os.path.exists(_paths.settings_path())
    except Exception:
        first_run = False
    app = MappingEditor(config_path, first_run=first_run)
    app._trace_file = _install_trace_on_signal()  # gardé ouvert
    app._singleton_srv = srv                     # garder la référence vivante
    _start_singleton_listener(app, srv)
    app.mainloop()


if __name__ == "__main__":
    main()
