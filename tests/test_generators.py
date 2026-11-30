"""Tests des generateurs : construction, valeurs attendues, cataloge IHM."""

from __future__ import annotations

import math

import pytest

from simulator import generators
from simulator.generators import build, catalog


# ==========================================
# Construction
# ==========================================


def test_build_chaine_et_dict():
    assert isinstance(build("sine"), generators.Sine)
    assert isinstance(build({"type": "sine", "period": 5}), generators.Sine)
    assert build({"type": "sine", "period": 5}).p("period") == 5


def test_build_inconnu():
    with pytest.raises(ValueError, match="Generateur inconnu"):
        build({"type": "pas_un_generateur"})


def test_cataloge_complet():
    cat = catalog()
    assert {c["type"] for c in cat} == set(generators.REGISTRY)
    for entree in cat:
        assert {"type", "label", "kind", "params"} <= set(entree)
        for param in entree["params"]:
            assert {"name", "label", "type", "default"} <= set(param)


# ==========================================
# Valeurs attendues
# ==========================================


def test_sine():
    g = build({"type": "sine", "amplitude": 2, "offset": 10, "period": 8})
    assert g.compute(2, 0.1, {}) == pytest.approx(12.0)      # t = periode/4 -> crete
    assert g.compute(0, 0.1, {}) == pytest.approx(10.0)


def test_cosine():
    g = build({"type": "cosine", "amplitude": 1, "offset": 0, "period": 4})
    assert g.compute(0, 0.1, {}) == pytest.approx(1.0)


def test_triangle():
    g = build({"type": "triangle", "min": 0, "max": 100, "period": 10})
    assert g.compute(0, 0.1, {}) == pytest.approx(0)
    assert g.compute(2.5, 0.1, {}) == pytest.approx(50)
    assert g.compute(5, 0.1, {}) == pytest.approx(100)


def test_sawtooth():
    g = build({"type": "sawtooth", "min": 0, "max": 10, "period": 4})
    assert g.compute(1, 0.1, {}) == pytest.approx(2.5)


def test_square_duty():
    g = build({"type": "square", "min": 0, "max": 100, "period": 10, "duty": 0.4})
    assert g.compute(3, 0.1, {}) == 100                      # 0.3 < 0.4
    assert g.compute(5, 0.1, {}) == 0


def test_ramp_wrap_et_clamp():
    g = build({"type": "ramp", "start": 0, "rate": 10, "min": 0, "max": 10, "mode": "wrap"})
    assert g.compute(0, 1.0, {}) == pytest.approx(0)         # 0 + 10, boucle a 0
    g = build({"type": "ramp", "start": 8, "rate": 10, "min": 0, "max": 10, "mode": "clamp"})
    assert g.compute(0, 1.0, {}) == pytest.approx(10)


def test_ramp_bounce():
    g = build({"type": "ramp", "start": 8, "rate": 10, "min": 0, "max": 10, "mode": "bounce"})
    assert g.compute(0, 1.0, {}) == pytest.approx(2.0)       # 18 reflechi sur la butee
    assert g.direction == -1.0


def test_counter():
    g = build({"type": "counter", "start": 0, "step": 2, "period": 1, "max": 10})
    assert g.compute(0.0, 0.1, {}) == pytest.approx(0)
    assert g.compute(2.5, 0.1, {}) == pytest.approx(4)       # 2 pas de 2
    assert g.compute(10.0, 0.1, {}) == pytest.approx(0)      # bouclage a 10


def test_sequence():
    g = build({"type": "sequence", "loop": True,
               "steps": [{"value": 0, "duration": 2}, {"value": 100, "duration": 2}]})
    assert g.compute(1, 0.1, {}) == 0
    assert g.compute(3, 0.1, {}) == 100
    assert g.compute(5, 0.1, {}) == 0                        # boucle


def test_toggle_bool():
    g = build({"type": "toggle", "period": 4, "duty": 0.5})
    assert g.compute(1, 0.1, {}) is True
    assert g.compute(3, 0.1, {}) is False
    g = build({"type": "toggle", "period": 4, "duty": 0.5, "invert": True})
    assert g.compute(1, 0.1, {}) is False


def test_pulse():
    g = build({"type": "pulse", "period": 10, "width": 1})
    assert g.compute(0.5, 0.1, {}) is True
    assert g.compute(5, 0.1, {}) is False


def test_random_bornes():
    g = build({"type": "random", "min": 10, "max": 20, "period": 1})
    for t in range(50):
        assert 10 <= g.compute(float(t), 0.1, {}) <= 20


def test_random_walk_borne():
    g = build({"type": "random_walk", "start": 0, "step": 100, "min": -1, "max": 1})
    valeur = 0.0
    for t in range(200):
        valeur = g.compute(float(t), 0.1, {})
    assert -1 <= valeur <= 1


def test_gaussian_proche_moyenne():
    g = build({"type": "gaussian", "mean": 50, "sigma": 1, "period": 0})
    echantillons = [g.compute(float(t), 0.1, {}) for t in range(500)]
    moyenne = sum(echantillons) / len(echantillons)
    assert abs(moyenne - 50) < 1


def test_manual_set_et_spec():
    g = build({"type": "manual", "value": 3})
    assert g.compute(0, 0.1, {}) == 3
    g.set(7)
    assert g.to_spec() == {"type": "manual", "value": 7}


def test_expression_contexte():
    g = build({"type": "expression", "expr": "a * 2 + t"})
    assert g.compute(1.0, 0.1, {"a": 20}) == 41.0


def test_to_spec_ronde():
    spec = {"type": "sine", "amplitude": 3, "period": 7}
    assert build(spec).to_spec() == spec


def test_describe():
    assert build("constant").describe().startswith("constant")
    assert "amplitude=2" in build({"type": "sine", "amplitude": 2}).describe()
