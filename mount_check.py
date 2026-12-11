#!/usr/bin/env python3
"""
Étape 1 (révisée) — Détection du type de source et vérification de sécurité
avant d'autoriser la propagation de suppressions vers Proton Drive.

Sert à DEUX usages :
  - le GUI, à l'édition d'un mapping : détecter automatiquement si une source est
    de type « nfs » (portée par un montage réseau) ou « local » (vrai disque),
    pour que l'utilisateur confirme avant d'enregistrer ;
  - le moteur, la nuit : vérifier qu'une source déclarée « nfs » est bien portée
    par un montage réseau VIVANT avant d'autoriser une suppression — protection
    contre une panne du NAS qui ferait apparaître la source vide.

Découverte importante sur l'environnement cible (via `findmnt`) : les dossiers
sous /home/<user>/ comme Documents, Images, etc. ne sont PAS des binds locaux —
ce sont des montages NFS directs (chacun avec sa propre SOURCE réseau). Donc dès
qu'un chemin dépend du NAS, il apparaît dans /proc/mounts avec un type nfs/nfs4.
Si le NAS tombe, ces montages disparaissent et le chemin retombe sur du local
(ext4) — ce qu'on détecte et qui doit bloquer les suppressions pour une source
déclarée « nfs ».
"""
__version__ = "1.1.0"   # version propre à CE fichier ; incrémentée quand il change (indépendant de GitHub)

import os

# Messages traduits. Import tolérant : le module sert aussi sur le NAS et dans
# des outils isolés ; sans i18n, l'anglais d'origine.
try:
    from i18n import _
except ImportError:
    def _(s):
        return s

# Les raisons ne disent que l'ÉTAT constaté ; la conséquence (suppressions
# désactivées…) est dite par l'appelant, dans sa propre phrase.


# Types de systèmes de fichiers considérés comme « réseau ».
NETWORK_FS_TYPES = {"nfs", "nfs4", "cifs", "smb3", "smbfs"}


def _read_mounts():
    """Lit /proc/mounts -> liste de (source, point, fstype).
    Décode les espaces encodés \\040 dans /proc/mounts."""
    mounts = []
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                src = parts[0].replace("\\040", " ")
                point = parts[1].replace("\\040", " ")
                fstype = parts[2]
                mounts.append((src, point, fstype))
    except OSError:
        pass
    return mounts


def _longest_mount_for(path, mounts):
    """Retourne le montage (src, point, fstype) dont le point est le plus long
    préfixe du chemin — le système de fichiers qui porte réellement ce chemin."""
    real = os.path.realpath(path)
    best = None
    best_len = -1
    for src, point, fstype in mounts:
        p = point.rstrip("/") or "/"
        if real == p or real.startswith(p + "/") or p == "/":
            if len(p) > best_len:
                best = (src, point, fstype)
                best_len = len(p)
    return best


def detect_source_kind(path):
    """Détecte le type d'une source et retourne un dict de diagnostic :
      {
        "kind":        "nfs" | "local" | "missing",
        "mount_point": point de montage porteur (ou None),
        "mount_src":   source du montage (ex. 192.168.1.10:/media/nas1) ou None,
        "fstype":      type du système de fichiers porteur (ou None),
        "readable":    bool — la source est-elle listable sans erreur,
        "detail":      message lisible
      }

    Utilisé par le GUI pour proposer une détection (que l'utilisateur confirme).
    """
    result = {
        "kind": "missing", "mount_point": None, "mount_src": None,
        "fstype": None, "readable": False, "detail": "",
    }

    if not os.path.exists(path):
        result["detail"] = _("Source not found: {p}").format(p=path)
        return result

    mounts = _read_mounts()
    mount = _longest_mount_for(path, mounts)
    if mount is not None:
        src, point, fstype = mount
        result["mount_point"] = point
        result["mount_src"] = src
        result["fstype"] = fstype
        result["kind"] = "nfs" if fstype in NETWORK_FS_TYPES else "local"

    # Test d'accès en lecture (un montage effondré lève ici).
    try:
        with os.scandir(path) as it:
            for _entry in it:
                break
        result["readable"] = True
    except OSError as e:
        result["readable"] = False
        result["detail"] = _("Source unreadable: {e}").format(e=e)
        return result

    if result["kind"] == "nfs":
        result["detail"] = _("Detected as NFS (network) — carried by {s} "
                             "on {m}.").format(s=result["mount_src"],
                                               m=result["mount_point"])
    elif result["kind"] == "local":
        result["detail"] = _("Detected as LOCAL — carried by {m} "
                             "(type {t}).").format(m=result["mount_point"],
                                                   t=result["fstype"])
    return result


def source_is_safe_for_delete(source_path, expected_kind, verbose=False):
    """Garde-fou du MOTEUR, appelé avant toute suppression dans un mapping.

    `expected_kind` est le type déclaré dans le mapping ("nfs" ou "local"),
    confirmé par l'utilisateur à l'édition.

    Règles :
      - source doit exister, être un dossier, et être lisible ;
      - si expected_kind == "nfs", la source DOIT actuellement être portée par un
        montage réseau (nfs/nfs4...). Si elle est retombée sur du local (NAS
        déconnecté), on refuse — c'est la protection clé ;
      - si expected_kind == "local", on exige juste existence + lisibilité.

    Retour : (ok: bool, raison: str). ok=False => AUCUNE suppression dans ce
    mapping (les uploads, eux, continuent).
    """
    if not os.path.exists(source_path):
        return False, _("source not found: {p}").format(p=source_path)
    if not os.path.isdir(source_path):
        return False, _("source is not a folder: {p}").format(p=source_path)

    info = detect_source_kind(source_path)

    if not info["readable"]:
        return False, _("source unreadable (mount gone?): {p}").format(
            p=source_path)

    if expected_kind == "nfs":
        if info["kind"] != "nfs":
            # Le cas dangereux : on attendait du réseau, mais la source est
            # actuellement portée par du local -> le NAS est probablement tombé
            # et le chemin est vide. On refuse catégoriquement de supprimer.
            return False, _("source declared as NFS but now carried by {t} "
                            "on {m} — NAS disconnected?").format(
                                t=info["fstype"], m=info["mount_point"])
        if verbose:
            print(_("    [delete-guard] OK, NFS alive: {s}").format(
                s=info["mount_src"]))
        return True, "ok (nfs alive)"

    if expected_kind == "local":
        if verbose:
            print(_("    [delete-guard] OK, local: {p}").format(p=source_path))
        return True, "ok (local)"

    # expected_kind inconnu / absent -> sécurité : refus.
    return False, _("source type not declared for {p} (set “source_kind” in "
                    "the mapping)").format(p=source_path)
