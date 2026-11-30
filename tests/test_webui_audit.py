"""Tests de l'IHM : generation Telegraf, nettoyage JSON, et de l'audit."""

from __future__ import annotations

from simulator import audit
from simulator.config import AppConfig, TagConfig, allocate_addresses
from simulator.engine import Engine
from simulator.webui import _clean, byte_order, telegraf_config


def _etat() -> dict:
    tags = [
        TagConfig(name="temperature", dtype="float32", unit="degC"),
        TagConfig(name="defaut", dtype="int16"),
        TagConfig(name="alarme", dtype="bool"),
    ]
    allocate_addresses(tags)
    return Engine(AppConfig(tags=tags)).snapshot()


# ==========================================
# Generation Telegraf
# ==========================================


def test_byte_orders():
    assert byte_order(1, "big") == "AB"
    assert byte_order(1, "little") == "BA"
    assert byte_order(2, "big") == "ABCD"
    assert byte_order(2, "little") == "CDAB"
    assert byte_order(4, "little") == "GHEFCDAB"


def test_telegraf_contient_tous_les_tags():
    texte = telegraf_config(_etat())
    assert "[[inputs.modbus]]" in texte
    assert 'name = "temperature"' in texte
    assert 'data_type = "FLOAT32-IEEE"' in texte
    assert 'data_type = "INT16"' in texte
    assert 'address = [2]' in texte                         # apres float32 sur 0-1
    assert 'name = "alarme"' in texte                       # coil


def test_telegraf_scale_inverse():
    tags = [TagConfig(name="x", dtype="int16", scale=0.1)]
    allocate_addresses(tags)
    etat = Engine(AppConfig(tags=tags)).snapshot()
    assert "scale = 10" in telegraf_config(etat)


# ==========================================
# Nettoyage JSON
# ==========================================


def test_clean_nan():
    assert _clean({"a": float("nan"), "b": [float("inf"), 1]}) == {"a": None, "b": [None, 1]}


# ==========================================
# Audit
# ==========================================


def test_audit_ecrit_fichier(tmp_path):
    chemin = tmp_path / "audit.log"
    for traitement in list(audit.log.handlers):
        audit.log.removeHandler(traitement)
        traitement.close()
    audit.init(str(chemin))
    audit.tracer("alice", "192.168.1.5", "set temperature = 12")
    lignes = chemin.read_text(encoding="utf-8").strip().splitlines()
    assert len(lignes) == 1
    assert "alice" in lignes[0] and "set temperature = 12" in lignes[0]
    for traitement in list(audit.log.handlers):
        audit.log.removeHandler(traitement)
        traitement.close()
