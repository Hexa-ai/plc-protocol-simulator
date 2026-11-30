"""Tests du NMEA 0183 : phrases XDR, rendu des modeles, apercu sans effet
de bord, mobiles."""

from __future__ import annotations

import math

import pytest

from simulator.config import NmeaConfig, TagConfig
from simulator.engine import Tag
from simulator.nmea_position import Position
from simulator.nmea_sink import MAX_SENTENCE, NmeaSink, checksum, sentence


def _tags(*noms):
    tags = []
    for nom in noms:
        tag = Tag(TagConfig(name=nom, dtype="float32", unit="degC",
                            generator={"type": "constant", "value": 23.5}))
        tag.value = 23.5                       # comme apres un premier cycle
        tags.append(tag)
    return tags


# ==========================================
# Phrases XDR
# ==========================================


def test_xdr_unique_phrase_valide():
    sink = NmeaSink(NmeaConfig())
    phrases = sink.build_xdr(_tags("temperature"))
    assert len(phrases) == 1
    texte = phrases[0]
    assert texte.startswith("$IIXDR,") and texte.endswith("\r\n")
    corps = texte[1:texte.index("*")]
    assert "C,23.5,C,temperature" in corps
    assert texte[texte.index("*") + 1:-2] == checksum(corps)


def test_xdr_respecte_82_octets():
    sink = NmeaSink(NmeaConfig())
    tags = _tags(*[f"capteur_{i}_tres_long_nom" for i in range(40)])
    phrases = sink.build_xdr(tags)
    assert len(phrases) > 1                               # plusieurs phrases
    for texte in phrases:
        assert len(texte) <= MAX_SENTENCE
        assert texte.count("XDR") == 1


def test_xdr_talker_personnalise():
    sink = NmeaSink(NmeaConfig(talker="GP"))
    assert sink.build_xdr(_tags("t"))[0].startswith("$GPXDR")
    assert sink.build_xdr(_tags("t"), talker="SD")[0].startswith("$SDXDR")


# ==========================================
# Phrases libres
# ==========================================


def test_render_simple():
    texte, erreur = NmeaSink.render("HDT,{temperature},T", {"temperature": "23.5"})
    assert erreur == ""
    assert texte == "$HDT,23.5,T*" + checksum("HDT,23.5,T") + "\r\n"


def test_render_variable_inconnue():
    texte, erreur = NmeaSink.render("HDT,{fantome},T", {})
    assert texte == "" and "fantome" in erreur


def test_render_trop_longue():
    modele = "XDR," + "C,1,C,xx," * 40
    texte, erreur = NmeaSink.render(modele, {})
    assert texte and erreur                                # emise mais signalee


def test_build_custom_avec_time_date():
    sink = NmeaSink(NmeaConfig(sentences=["ZDA,{time},01,01,2026,00,00"]))
    sorties = sink.build_custom(_tags("temperature"))
    assert len(sorties) == 1 and sorties[0].startswith("$ZDA,")


def test_build_custom_variable_inconnue_ignoree():
    sink = NmeaSink(NmeaConfig(sentences=["XXX,{absent}"]))
    assert sink.build_custom(_tags("temperature")) == []


# ==========================================
# Apercus et mobiles
# ==========================================


def test_preview_ne_modifie_rien():
    sink = NmeaSink(NmeaConfig(talker="II"))
    avant = sink.cfg.talker
    etat = sink.preview(_tags("temperature"), modeles=["HDT,{temperature},T"],
                        talker="GP")
    assert sink.cfg.talker == avant                        # talker restaure
    assert etat["xdr"] and etat["nav"] == []
    assert etat["libres"][0]["erreur"] == ""
    assert "temperature" in etat["variables"]


def test_preview_position_sans_avancer():
    mobile = Position({"name": "bateau", "mode": "circle", "radius": 100, "speed": 10})
    sink = NmeaSink(NmeaConfig())
    lat_avant = mobile.lat
    etat = sink.preview([], positions=[mobile])
    assert mobile.lat == lat_avant                         # avancer=False
    assert etat["nav"] and etat["nav"][0].startswith("$GPGGA")


def test_position_circle_reste_sur_le_cercle():
    mobile = Position({"name": "m", "mode": "circle", "radius": 200, "speed": 5,
                       "lat": 48.0, "lon": -1.0})
    maintenant = mobile._last
    for i in range(1, 40):
        mobile.update(maintenant + i)
    dnord = (mobile.lat - 48.0) * 111320.0
    dest = (mobile.lon - (-1.0)) * 111320.0 * math.cos(math.radians(48.0))
    distance = (dnord ** 2 + dest ** 2) ** 0.5
    assert distance == pytest.approx(200, rel=0.05)


def test_position_rebond_pole():
    mobile = Position({"name": "m", "mode": "line", "lat": 89.99, "lon": 0.0,
                       "speed": 500, "course": 0})
    maintenant = mobile._last
    mobile.update(maintenant + 10)
    assert -90 <= mobile.lat <= 90
    assert mobile.course == pytest.approx(180, abs=1)      # demi-tour
