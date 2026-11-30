"""Fil d'audit des actions de pilotage : qui a change quoi, quand, d'ou.

Chaque ligne : ``horodatage  utilisateur  origine  action``. Le journal est
ecrit dans ``web.audit_file`` (``audit.log`` par defaut) et n'est pas mele aux
logs courants. Les actions de l'IHM portent le nom de l'utilisateur connecte ;
les ecritures faites par un client Modbus / OPC UA / BACnet / S7 portent
``reseau``.
"""

from __future__ import annotations

import logging

log = logging.getLogger("audit")


def init(chemin: str) -> None:
    """Envoie le fil d'audit dans un fichier (appel idempotent)."""
    if log.handlers:
        return
    fichier = logging.FileHandler(chemin, encoding="utf-8")
    fichier.setFormatter(logging.Formatter(
        "%(asctime)s  %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    log.addHandler(fichier)
    log.setLevel(logging.INFO)      # ne dependre ni du niveau racine ni de basicConfig
    log.propagate = False


def tracer(utilisateur: str, origine: str, action: str) -> None:
    """Ecrit une ligne d'audit."""
    log.info("%s  %s  %s", utilisateur or "anonyme", origine, action)
