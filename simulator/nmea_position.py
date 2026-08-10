"""Mobiles simules pour le NMEA 0183 : une position qui se deplace.

Propre au NMEA : contrairement aux tags, une position n'est pas une valeur
scalaire et n'a donc pas d'equivalent en Modbus, OPC UA, BACnet ou S7.

Chaque mobile produit les phrases de navigation normalisees (GGA, RMC, VTG,
GLL, HDT, ZDA) et met a disposition ses grandeurs dans les phrases libres :

    {bateau_lat}      latitude au format NMEA (ddmm.mmmm)
    {bateau_lat_dir}  N ou S
    {bateau_lon}      longitude au format NMEA (dddmm.mmmm)
    {bateau_lon_dir}  E ou W
    {bateau_lat_deg}  latitude en degres decimaux
    {bateau_lon_deg}  longitude en degres decimaux
    {bateau_speed}    vitesse en noeuds
    {bateau_speed_kmh} vitesse en km/h
    {bateau_course}   route sur le fond en degres vrais
    {bateau_alt}      altitude en metres
"""

from __future__ import annotations

import math
import random
import time
from typing import Any, Dict, List

METRES_PAR_DEGRE = 111320.0     # 1 degre de latitude, approximation usuelle
NOEUD_EN_MS = 1852.0 / 3600.0   # 1 noeud = 1852 m/h

MODES = ("line", "circle", "random_walk", "static")
PHRASES = ("GGA", "RMC", "VTG", "GLL", "HDT", "ZDA")


def format_lat(deg: float) -> tuple:
    """Latitude en ddmm.mmmm + hemisphere, comme l'exige la norme."""
    direction = "N" if deg >= 0 else "S"
    deg = abs(deg)
    degres = int(deg)
    minutes = (deg - degres) * 60.0
    return f"{degres:02d}{minutes:07.4f}", direction


def format_lon(deg: float) -> tuple:
    """Longitude en dddmm.mmmm + hemisphere (trois chiffres de degres)."""
    direction = "E" if deg >= 0 else "W"
    deg = abs(deg)
    degres = int(deg)
    minutes = (deg - degres) * 60.0
    return f"{degres:03d}{minutes:07.4f}", direction


class Position:
    """Un mobile : position de depart, allure, et mode de deplacement."""

    def __init__(self, spec: Dict[str, Any]):
        spec = dict(spec or {})
        self.name = str(spec.get("name", "position")).strip()
        if not self.name.isidentifier():
            raise ValueError(
                f"Nom de position invalide : '{self.name}'. Utiliser des lettres, "
                "chiffres et underscore, sans espace ni accent."
            )

        self.lat0 = float(spec.get("lat", 48.1173))
        self.lon0 = float(spec.get("lon", -1.6778))
        if not -90.0 <= self.lat0 <= 90.0:
            raise ValueError("La latitude doit etre comprise entre -90 et 90")
        if not -180.0 <= self.lon0 <= 180.0:
            raise ValueError("La longitude doit etre comprise entre -180 et 180")

        self.mode = str(spec.get("mode", "line")).lower()
        if self.mode not in MODES:
            raise ValueError(
                f"Mode de deplacement inconnu : '{self.mode}'. "
                f"Choix possibles : {', '.join(MODES)}"
            )

        self.speed = float(spec.get("speed", 5.0))          # noeuds
        self.course0 = float(spec.get("course", 90.0)) % 360.0
        self.radius = float(spec.get("radius", 200.0))      # metres, mode circle
        self.altitude = float(spec.get("altitude", 0.0))
        self.talker = str(spec.get("talker", "GP")).upper()[:2] or "GP"

        phrases = spec.get("sentences", ["GGA", "RMC", "VTG"])
        if isinstance(phrases, str):
            phrases = [p.strip() for p in phrases.replace(",", " ").split()]
        self.sentences = [p.upper() for p in phrases if p]
        for p in self.sentences:
            if p not in PHRASES:
                raise ValueError(
                    f"Phrase de navigation inconnue : '{p}'. "
                    f"Choix possibles : {', '.join(PHRASES)}"
                )

        # etat courant
        self.lat = self.lat0
        self.lon = self.lon0
        self.course = self.course0
        self.started = time.monotonic()
        self._last = self.started

    # -- deplacement ------------------------------------------------------
    def update(self, maintenant: float | None = None) -> None:
        maintenant = time.monotonic() if maintenant is None else maintenant
        dt = max(0.0, maintenant - self._last)
        self._last = maintenant
        if dt <= 0:
            return
        t = maintenant - self.started

        if self.mode == "static":
            return

        if self.mode == "circle":
            # Tour complet dont la duree decoule de la vitesse et du rayon.
            perimetre = 2.0 * math.pi * max(self.radius, 1.0)
            vitesse = max(self.speed * NOEUD_EN_MS, 1e-6)
            angle = 2.0 * math.pi * ((vitesse * t / perimetre) % 1.0)
            dnord = self.radius * math.cos(angle)
            dest = self.radius * math.sin(angle)
            self.lat = self.lat0 + dnord / METRES_PAR_DEGRE
            self.lon = self.lon0 + dest / (METRES_PAR_DEGRE *
                                           max(math.cos(math.radians(self.lat0)), 1e-6))
            # la route est tangente au cercle
            self.course = (math.degrees(angle) + 90.0) % 360.0
            return

        if self.mode == "random_walk":
            # La route derive doucement plutot que de sauter d'un cap a l'autre.
            self.course = (self.course + random.uniform(-15.0, 15.0) * dt) % 360.0

        distance = self.speed * NOEUD_EN_MS * dt        # metres parcourus
        rad = math.radians(self.course)
        dnord = distance * math.cos(rad)
        dest = distance * math.sin(rad)
        self.lat += dnord / METRES_PAR_DEGRE
        self.lon += dest / (METRES_PAR_DEGRE *
                            max(math.cos(math.radians(self.lat)), 1e-6))

        # On reste dans un domaine valide : rebond aux poles, bouclage en longitude
        if self.lat > 90.0 or self.lat < -90.0:
            self.lat = max(-90.0, min(90.0, self.lat))
            self.course = (180.0 - self.course) % 360.0
        if self.lon > 180.0:
            self.lon -= 360.0
        elif self.lon < -180.0:
            self.lon += 360.0

    # -- restitution ------------------------------------------------------
    def variables(self) -> Dict[str, str]:
        lat, lat_dir = format_lat(self.lat)
        lon, lon_dir = format_lon(self.lon)
        return {
            f"{self.name}_lat": lat,
            f"{self.name}_lat_dir": lat_dir,
            f"{self.name}_lon": lon,
            f"{self.name}_lon_dir": lon_dir,
            f"{self.name}_lat_deg": f"{self.lat:.6f}",
            f"{self.name}_lon_deg": f"{self.lon:.6f}",
            f"{self.name}_speed": f"{self.speed:.1f}",
            f"{self.name}_speed_kmh": f"{self.speed * 1.852:.1f}",
            f"{self.name}_course": f"{self.course:05.1f}",
            f"{self.name}_alt": f"{self.altitude:.1f}",
        }

    def bodies(self) -> List[str]:
        """Corps des phrases de navigation, sans '$' ni somme de controle."""
        maintenant = time.gmtime()
        heure = time.strftime("%H%M%S", maintenant) + ".00"
        date = time.strftime("%d%m%y", maintenant)
        lat, lat_dir = format_lat(self.lat)
        lon, lon_dir = format_lon(self.lon)
        vitesse = f"{self.speed:.1f}"
        route = f"{self.course:05.1f}"
        tk = self.talker

        modeles = {
            # position, qualite 1 (GPS), 8 satellites, HDOP 0.9
            "GGA": (f"{tk}GGA,{heure},{lat},{lat_dir},{lon},{lon_dir},1,08,0.9,"
                    f"{self.altitude:.1f},M,0.0,M,,"),
            # A = donnees valides, A final = mode autonome
            "RMC": (f"{tk}RMC,{heure},A,{lat},{lat_dir},{lon},{lon_dir},"
                    f"{vitesse},{route},{date},,,A"),
            "VTG": (f"{tk}VTG,{route},T,,M,{vitesse},N,"
                    f"{self.speed * 1.852:.1f},K,A"),
            "GLL": f"{tk}GLL,{lat},{lat_dir},{lon},{lon_dir},{heure},A,A",
            "HDT": f"{tk}HDT,{route},T",
            "ZDA": (f"{tk}ZDA,{heure},{time.strftime('%d', maintenant)},"
                    f"{time.strftime('%m', maintenant)},"
                    f"{time.strftime('%Y', maintenant)},00,00"),
        }
        return [modeles[p] for p in self.sentences if p in modeles]

    def to_spec(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "lat": self.lat0,
            "lon": self.lon0,
            "mode": self.mode,
            "speed": self.speed,
            "course": self.course0,
            "radius": self.radius,
            "altitude": self.altitude,
            "talker": self.talker,
            "sentences": list(self.sentences),
        }

    def as_dict(self) -> Dict[str, Any]:
        """Etat courant, pour l'IHM."""
        d = self.to_spec()
        d.update({
            "lat_now": round(self.lat, 6),
            "lon_now": round(self.lon, 6),
            "course_now": round(self.course, 1),
        })
        return d
