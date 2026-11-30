"""Tests du moteur : calcul des tags, pilotage, ajout/suppression a chaud,
sauvegarde de la configuration."""

from __future__ import annotations

import pytest

from simulator.config import AppConfig, TagConfig, allocate_addresses, load_config
from simulator.engine import Engine, Tag


def _cfg() -> AppConfig:
    tags = [
        TagConfig(name="t1", dtype="float32",
                  generator={"type": "constant", "value": 10.0}),
        TagConfig(name="manuel", dtype="float32",
                  generator={"type": "manual", "value": 1.0}),
        TagConfig(name="b1", dtype="bool",
                  generator={"type": "constant", "value": False}),
    ]
    allocate_addresses(tags)        # load_config le fait ; ici on est en interne
    return AppConfig(tags=tags)


# ==========================================
# Tag.compute : scale, deadband, forçage
# ==========================================


def test_tag_scale():
    tag = Tag(TagConfig(name="x", dtype="float32",
                        generator={"type": "constant", "value": 10.0}, scale=2.0))
    assert tag.compute(0, 0.1, {}) == 20.0


def test_tag_deadband():
    tag = Tag(TagConfig(name="x", dtype="float32",
                        generator={"type": "constant", "value": 0.5}, deadband=1.0))
    assert tag.compute(0, 0.1, {}) == 0       # variation < deadband : on garde l'ancienne


def test_tag_updated_at():
    tag = Tag(TagConfig(name="x", dtype="float32",
                        generator={"type": "constant", "value": 7.0}))
    assert tag.updated_at == 0.0
    tag.compute(0, 0.1, {})
    assert tag.updated_at > 0.0


def test_tag_force_prioritaire():
    tag = Tag(TagConfig(name="x", dtype="float32",
                        generator={"type": "sine", "period": 4}))
    tag.forced = True
    tag.override = 99.0
    assert tag.compute(1.0, 0.1, {}) == 99.0


def test_tag_bool_coerce():
    tag = Tag(TagConfig(name="x", dtype="bool",
                        generator={"type": "constant", "value": 1}))
    assert tag.compute(0, 0.1, {}) is True


# ==========================================
# Pilotage
# ==========================================


def test_set_value_force():
    engine = Engine(_cfg())
    engine.set_value("t1", 42.0)
    assert engine.by_name["t1"].value == 42.0
    assert engine.by_name["t1"].forced is True
    assert engine._dirty is False             # un forcage n'est pas persiste


def test_set_value_manuel_persiste():
    engine = Engine(_cfg())
    engine.set_value("manuel", 5.0)
    assert engine._dirty is True              # consigne manuelle : a sauver


def test_release():
    engine = Engine(_cfg())
    engine.set_value("t1", 42.0)
    engine.release("t1")
    assert engine.by_name["t1"].forced is False
    assert engine.by_name["t1"].override is None


def test_toggle():
    engine = Engine(_cfg())
    engine.toggle("b1")
    assert engine.by_name["b1"].value is True


def test_tag_inconnu():
    engine = Engine(_cfg())
    with pytest.raises(KeyError):
        engine.set_value("absent", 1)
    with pytest.raises(KeyError):
        engine.release("absent")
    with pytest.raises(KeyError):
        engine.remove_tag("absent")


# ==========================================
# Ajout / suppression a chaud
# ==========================================


def test_add_tag_alloue_adresse():
    engine = Engine(_cfg())
    spec = engine.add_tag({"name": "nouveau", "dtype": "int16"})
    assert spec["address"] == 4               # 0-3 occupes par les deux float32
    assert "nouveau" in engine.by_name


def test_add_tag_conflit_adresse():
    engine = Engine(_cfg())
    with pytest.raises(ValueError, match="occupee"):
        engine.add_tag({"name": "x", "dtype": "int16", "address": 0})


def test_add_tag_nom_duplique():
    engine = Engine(_cfg())
    with pytest.raises(ValueError, match="existe deja"):
        engine.add_tag({"name": "t1", "dtype": "int16"})


def test_add_tag_nom_invalide():
    engine = Engine(_cfg())
    with pytest.raises(ValueError):
        engine.add_tag({"name": "avec espace", "dtype": "int16"})
    with pytest.raises(ValueError):
        engine.add_tag({"name": "t1", "dtype": "inexistant"})


def test_add_tag_generateur_inconnu():
    engine = Engine(_cfg())
    with pytest.raises(ValueError, match="Generateur inconnu"):
        engine.add_tag({"name": "z", "dtype": "int16",
                        "generator": {"type": "machine_a_cafe"}})


def test_remove_tag():
    engine = Engine(_cfg())
    engine.add_tag({"name": "temporaire", "dtype": "int16"})
    engine.remove_tag("temporaire")
    assert "temporaire" not in engine.by_name
    assert all(t.name != "temporaire" for t in engine.tags)


# ==========================================
# Sauvegarde / rechargement
# ==========================================


def test_save_puis_reload(tmp_path):
    chemin = str(tmp_path / "config.yaml")
    engine = Engine(_cfg(), config_path=chemin)
    engine.add_tag({"name": "ajoute", "dtype": "int32"})
    engine.save()
    recharge = load_config(chemin)
    assert {t.name for t in recharge.tags} == {"t1", "manuel", "b1", "ajoute"}
    assert recharge.tags[0].dtype == "float32"


def test_bak_preserve_version_manuscrite(tmp_path):
    chemin = tmp_path / "config.yaml"
    original = "# mes commentaires a la main\nscan_ms: 200\n"
    chemin.write_text(original, encoding="utf-8")
    engine = Engine(_cfg(), config_path=str(chemin))
    engine.save()
    bak = tmp_path / "config.yaml.bak"
    assert bak.read_text(encoding="utf-8") == original
    engine.save()                                 # second salut : le .bak ne bouge pas
    assert bak.read_text(encoding="utf-8") == original


# ==========================================
# Snapshot
# ==========================================


def test_snapshot():
    engine = Engine(_cfg())
    etat = engine.snapshot()
    assert {"uptime", "cycles", "tags", "servers", "scan_ms"} <= set(etat)
    assert len(etat["tags"]) == 3
    t = next(x for x in etat["tags"] if x["name"] == "t1")
    assert t["words"] == 2 and t["area"] == "holding"
