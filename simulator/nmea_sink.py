"""Diffusion NMEA 0183 sur TCP (port 10110 par convention).

Le serveur emet en continu des phrases ASCII vers tous les clients connectes.
C'est un flux a sens unique : le protocole NMEA 0183 ne prevoit pas d'ecriture
depuis le client, contrairement a Modbus, OPC UA, BACnet et S7.

Chaque tag est publie dans une phrase **XDR** (Transducer Measurement), la
phrase normalisee qui transporte des mesures quelconques :

    $IIXDR,C,23.5,C,temperature,P,1.02,B,pression*hh<CR><LF>
           |  |   |      |
           |  |   |      +-- nom du capteur
           |  |   +--------- unite
           |  +------------- valeur
           +---------------- type de capteur

Des phrases libres (GGA, RMC, HDT...) peuvent etre ajoutees dans la
configuration ; elles acceptent {nom_du_tag}, {time} et {date}.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Tuple

from .config import NmeaConfig, nmea_transducer
from .engine import Sink, Tag
from .nmea_position import Position

log = logging.getLogger("nmea")

MAX_SENTENCE = 82          # octets, $ et CRLF compris (norme NMEA 0183)
MAX_BUFFER = 262144        # au-dela, le client est considere trop lent


def checksum(corps: str) -> str:
    """XOR de tous les caracteres situes entre le '$' et le '*'."""
    valeur = 0
    for c in corps:
        valeur ^= ord(c)
    return f"{valeur:02X}"


def sentence(corps: str) -> str:
    """Encadre un corps de phrase : '$', somme de controle et CRLF."""
    return f"${corps}*{checksum(corps)}\r\n"


def clean(texte: str, longueur: int = 12) -> str:
    """Un champ NMEA ne peut contenir ni virgule, ni etoile, ni non-ASCII."""
    garde = [c for c in str(texte) if c.isalnum() or c in "_-"]
    return "".join(garde)[:longueur] or "TAG"


def format_value(tag: Tag) -> str:
    if tag.cfg.is_bool:
        return "1" if tag.value else "0"
    if tag.cfg.dtype.startswith("float"):
        return f"{float(tag.value):.3f}".rstrip("0").rstrip(".") or "0"
    return str(int(tag.value))


class NmeaSink(Sink):
    name = "nmea"

    def __init__(self, cfg: NmeaConfig):
        self.cfg = cfg
        self.server: asyncio.AbstractServer | None = None
        self._clients: Dict[asyncio.StreamWriter, str] = {}
        self._tags: List[Tag] = []
        self._last_emit = 0.0
        self.sentences_sent = 0
        self._signales: set = set()   # modeles deja signales, pour ne pas
                                      # repeter la meme erreur a chaque cycle
        self.positions: List[Position] = self.build_positions(cfg.positions)

    @staticmethod
    def build_positions(specs) -> List[Position]:
        """Construit les mobiles, en refusant les doublons de nom."""
        mobiles, vus = [], set()
        for spec in specs or []:
            mobile = Position(spec)
            if mobile.name in vus:
                raise ValueError(f"Position dupliquee : '{mobile.name}'")
            vus.add(mobile.name)
            mobiles.append(mobile)
        return mobiles

    # -- cycle de vie -----------------------------------------------------
    async def start(self, tags: List[Tag]) -> None:
        self._tags = [t for t in tags if t.cfg.nmea]
        self.server = await asyncio.start_server(
            self._on_client, self.cfg.host, self.cfg.port)
        log.info(
            "Serveur NMEA 0183 en ecoute sur %s:%s (%s phrases/s, talker %s, %s tags)",
            self.cfg.host, self.cfg.port,
            round(1000 / max(self.cfg.interval_ms, 1), 2),
            self.cfg.talker, len(self._tags),
        )

    async def _on_client(self, reader: asyncio.StreamReader,
                         writer: asyncio.StreamWriter) -> None:
        pair = writer.get_extra_info("peername")
        adresse = f"{pair[0]}:{pair[1]}" if pair else "?"
        if len(self._clients) >= self.cfg.max_clients:
            log.warning("Client NMEA refuse (%s deja connectes) : %s",
                        len(self._clients), adresse)
            writer.close()
            return
        self._clients[writer] = adresse
        log.info("Client NMEA connecte : %s (%s au total)", adresse, len(self._clients))
        try:
            # Flux sortant uniquement : on lit pour detecter la deconnexion,
            # et on ignore ce que le client pourrait envoyer.
            while await reader.read(1024):
                pass
        except (ConnectionError, OSError):
            pass
        finally:
            self._clients.pop(writer, None)
            try:
                writer.close()
            except Exception:  # pragma: no cover
                pass
            log.info("Client NMEA deconnecte : %s (%s restants)",
                     adresse, len(self._clients))

    # -- construction des phrases -----------------------------------------
    def build(self, tags: List[Tag], talker: str | None = None,
              positions: List[Position] | None = None) -> List[str]:
        talker = talker or self.cfg.talker
        positions = self.positions if positions is None else positions
        return (self.build_xdr(tags, talker)
                + self.build_nav(positions) + self.build_custom(tags))

    def build_nav(self, positions: List[Position] | None = None,
                  avancer: bool = True) -> List[str]:
        """Phrases de navigation des mobiles simules."""
        phrases = []
        for mobile in (self.positions if positions is None else positions):
            if avancer:
                mobile.update()
            for corps in mobile.bodies():
                phrases.append(sentence(corps))
        return phrases

    def build_xdr(self, tags: List[Tag], talker: str | None = None) -> List[str]:
        phrases: List[str] = []
        prefixe = f"{(talker or self.cfg.talker).upper()[:2]}XDR"

        groupes = []
        for tag in tags:
            typ, unite = nmea_transducer(tag.cfg)
            ident = clean(tag.cfg.nmea_id or tag.name)
            groupes.append(f"{typ},{format_value(tag)},{unite},{ident}")

        # On remplit chaque phrase au maximum sans depasser les 82 octets
        # imposes par la norme ($ + corps + * + 2 caracteres + CRLF).
        courant = ""
        for groupe in groupes:
            essai = f"{courant},{groupe}" if courant else f"{prefixe},{groupe}"
            if len(essai) + 6 > MAX_SENTENCE:
                if courant:
                    phrases.append(sentence(courant))
                courant = f"{prefixe},{groupe}"
            else:
                courant = essai
        if courant:
            phrases.append(sentence(courant))
        return phrases

    def variables(self, tags: List[Tag]) -> Dict[str, str]:
        """Valeurs disponibles dans un modele de phrase."""
        maintenant = time.gmtime()
        valeurs: Dict[str, str] = {t.name: format_value(t) for t in tags}
        valeurs["time"] = time.strftime("%H%M%S", maintenant) + ".00"
        valeurs["date"] = time.strftime("%d%m%y", maintenant)
        for mobile in self.positions:
            valeurs.update(mobile.variables())
        return valeurs

    @staticmethod
    def render(modele: str, valeurs: Dict[str, str]) -> Tuple[str, str]:
        """Rend un modele. Renvoie (phrase, erreur) : l'un des deux est vide."""
        modele = (modele or "").strip()
        if not modele:
            return "", "phrase vide"
        try:
            corps = modele.format(**valeurs)
        except KeyError as exc:
            return "", f"variable inconnue : {exc.args[0]}"
        except (IndexError, ValueError) as exc:
            return "", f"modele mal forme : {exc}"
        corps = corps.lstrip("$").split("*")[0]
        if not corps:
            return "", "phrase vide"
        texte = sentence(corps)
        if len(texte) > MAX_SENTENCE:
            return texte, (f"{len(texte)} octets : depasse les {MAX_SENTENCE} "
                           "octets de la norme")
        return texte, ""

    def build_custom(self, tags: List[Tag],
                     modeles: List[str] | None = None) -> List[str]:
        """Phrases libres definies dans la configuration."""
        modeles = self.cfg.sentences if modeles is None else modeles
        if not modeles:
            return []
        valeurs = self.variables(tags)
        sorties = []
        for modele in modeles:
            texte, erreur = self.render(modele, valeurs)
            if erreur and not texte:
                if modele not in self._signales:
                    log.error("Phrase NMEA ignoree (%s) : %s", erreur, modele)
                    self._signales.add(modele)
                continue
            if erreur:
                if modele not in self._signales:
                    log.warning("Phrase NMEA hors norme (%s) : %s", erreur, modele)
                    self._signales.add(modele)
            sorties.append(texte)
        return sorties

    def preview(self, tags: List[Tag], modeles: List[str] | None = None,
                talker: str | None = None,
                positions: List[Position] | None = None) -> Dict[str, Any]:
        """Rend les phrases pour verification, sans rien emettre ni modifier.

        Les reglages en attente (talker, mobiles) sont passees en parametres
        aux constructeurs : l'etat du serveur n'est jamais modifie, meme si
        l'emission tourne pendant l'apercu.
        """
        mobiles = self.positions if positions is None else positions
        xdr = [p.rstrip("\r\n") for p in self.build_xdr(tags, talker)]
        # avancer=False : l'apercu ne fait pas progresser les mobiles en service
        nav = [p.rstrip("\r\n") for p in self.build_nav(mobiles, avancer=False)]
        valeurs = self.variables(tags)
        etat_mobiles = [m.as_dict() for m in mobiles]
        libres = []
        for modele in (self.cfg.sentences if modeles is None else modeles):
            if not (modele or "").strip():
                continue
            texte, erreur = self.render(modele, valeurs)
            libres.append({
                "modele": modele,
                "phrase": texte.rstrip("\r\n"),
                "erreur": erreur,
                "octets": len(texte) if texte else 0,
            })
        return {
            "xdr": xdr,
            "nav": nav,
            "positions": etat_mobiles,
            "libres": libres,
            "variables": sorted(valeurs),
            "max_octets": MAX_SENTENCE,
        }

    # -- emission ---------------------------------------------------------
    async def publish(self, tags: List[Tag]) -> None:
        maintenant = time.monotonic()
        if maintenant - self._last_emit < self.cfg.interval_ms / 1000.0:
            return
        self._last_emit = maintenant
        if not self._clients:
            return

        donnees = "".join(self.build(list(self._tags))).encode("ascii", "replace")
        if not donnees:
            return

        for writer in list(self._clients):
            try:
                # Un client qui ne consomme pas assez vite est ecarte plutot
                # que de faire gonfler la memoire du simulateur.
                transport = writer.transport
                if transport is not None and \
                        transport.get_write_buffer_size() > MAX_BUFFER:
                    log.warning("Client NMEA trop lent, deconnecte : %s",
                                self._clients.get(writer))
                    writer.close()
                    self._clients.pop(writer, None)
                    continue
                writer.write(donnees)
            except (ConnectionError, OSError):
                self._clients.pop(writer, None)
        self.sentences_sent += 1

    # -- ajout / suppression a chaud --------------------------------------
    async def add_tag(self, tag: Tag) -> None:
        if tag.cfg.nmea and tag not in self._tags:
            self._tags.append(tag)

    async def remove_tag(self, tag: Tag) -> None:
        self._tags = [t for t in self._tags if t.name != tag.name]

    def describe(self) -> Dict[str, Any]:
        return {
            "host": self.cfg.host,
            "port": self.cfg.port,
            "interval_ms": self.cfg.interval_ms,
            "talker": self.cfg.talker.upper()[:2],
            "clients": len(self._clients),
            "custom_sentences": len(self.cfg.sentences),
            "positions": len(self.positions),
        }

    async def stop(self) -> None:
        for writer in list(self._clients):
            try:
                writer.close()
            except Exception:  # pragma: no cover
                pass
        self._clients.clear()
        if self.server is not None:
            self.server.close()
            try:
                await self.server.wait_closed()
            except Exception:  # pragma: no cover
                pass
