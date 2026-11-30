"""Tests des fonctions critiques : encodages protocolaires, allocation
d'adresses, evaluation securisee, phrases NMEA."""

from __future__ import annotations

import base64
import math
import struct

import pytest

from simulator import safe_eval
from simulator.webui import verifier_auth
from simulator.config import (
    TagConfig,
    allocate_addresses,
    coerce,
    decode,
    encode,
    load_config,
)
from simulator.nmea_sink import checksum, sentence
from simulator.nmea_position import Position, format_lat, format_lon


# ==========================================
# Encodage / decodage Modbus
# ==========================================


@pytest.mark.parametrize("dtype,value", [
    ("int16", -1234),
    ("uint16", 65535),
    ("int32", -2147483648),
    ("uint32", 4294967295),
    ("float32", 3.5),
    ("float64", math.pi),
])
@pytest.mark.parametrize("word_order", ["big", "little"])
def test_encode_decode_roundtrip(dtype, value, word_order):
    assert decode(dtype, encode(dtype, value, word_order), word_order) == pytest.approx(value)


def test_encode_int16_masque():
    assert encode("int16", -1) == [0xFFFF]


def test_encode_int32_borne():
    # au-dela de la plage : bornage au lieu d'une exception struct
    assert decode("int32", encode("int32", 2 ** 40)) == 2147483647


def test_decode_int16_negatif():
    assert decode("int16", [0xFFFF]) == -1


def test_coerce_bornage_entier():
    assert coerce("uint16", 70000) == 65535
    assert coerce("int16", "-5.4") == -5


def test_coerce_bool_texte():
    assert coerce("bool", "vrai") is True
    assert coerce("bool", "0") is False


def test_encode_bool_refuse():
    with pytest.raises(ValueError):
        encode("bool", True)


# ==========================================
# Allocation d'adresses Modbus
# ==========================================


def test_allocation_booleens_et_registres():
    tags = [
        TagConfig(name="a", dtype="bool"),
        TagConfig(name="b", dtype="bool"),
        TagConfig(name="c", dtype="float32"),
        TagConfig(name="d", dtype="int16"),
        TagConfig(name="e", dtype="float64"),
    ]
    allocate_addresses(tags)
    assert [t.address for t in tags[:2]] == [0, 1]
    assert [t.address for t in tags[2:]] == [0, 2, 3]  # float32=2 mots, int16=1, float64=4


def test_allocation_respecte_adresses_imposees():
    tags = [
        TagConfig(name="a", dtype="int16", address=10),
        TagConfig(name="b", dtype="int16"),
    ]
    allocate_addresses(tags)
    assert tags[1].address == 0


def test_conflit_adresses():
    tags = [
        TagConfig(name="a", dtype="int32", address=0),
        TagConfig(name="b", dtype="int16", address=1),
    ]
    with pytest.raises(ValueError, match="Conflit"):
        allocate_addresses(tags)


# ==========================================
# Evaluation securisee des formules
# ==========================================


def test_safe_eval_arithmetique():
    ns = {"math": math, "t": 2.0, "temperature": 20.0}
    assert safe_eval.safe_eval("temperature * 1.8 + 32", ns) == pytest.approx(68.0)
    assert safe_eval.safe_eval("math.sin(t) > 0", ns) is True
    assert safe_eval.safe_eval("min(3, max(1, temperature))", ns) == 3
    assert safe_eval.safe_eval("t > 1 and t < 3", ns) is True


@pytest.mark.parametrize("formule", [
    "__import__('os').system('echo pwned')",
    "().__class__.__bases__[0]",
    "open('/etc/passwd')",
    "lambda: 1",
    "[x for x in range(10)]",
    "f'{t}'",
    "math.__loader__.exec_module(0)",
])
def test_safe_eval_refuse(formule):
    with pytest.raises(ValueError):
        safe_eval.safe_eval(formule, {"math": math, "t": 1.0})


def test_safe_eval_variable_inconnue():
    with pytest.raises(ValueError, match="inconnue"):
        safe_eval.safe_eval("connue + 1", {})


# ==========================================
# NMEA 0183
# ==========================================


def test_checksum():
    # somme de controle de l'exemple de la norme NMEA 0183
    assert checksum("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,") == "47"
    texte = sentence("XDR,C,23.5,C,temp")
    assert texte.startswith("$") and texte.endswith("\r\n")
    corps = texte[1:texte.index("*")]
    assert texte[texte.index("*") + 1:texte.index("\r")] == checksum(corps)


def test_format_lat_lon():
    lat, nd = format_lat(48.1173)
    lon, ew = format_lon(-1.6778)
    assert lat == "4807.0380" and nd == "N"
    assert lon == "00140.6680" and ew == "W"


def test_position_mobiles():
    mobile = Position({"name": "bateau", "lat": 48.0, "lon": -1.0,
                       "mode": "line", "speed": 5.0, "sentences": ["GGA"]})
    corps = mobile.bodies()
    assert len(corps) == 1 and corps[0].startswith("GPGGA")


def test_position_mode_inconnu():
    with pytest.raises(ValueError, match="Mode"):
        Position({"name": "x", "mode": "helice"})


# ==========================================
# Chargement de la configuration
# ==========================================


def _ecrire(tmp_path, texte):
    chemin = tmp_path / "config.yaml"
    chemin.write_text(texte, encoding="utf-8")
    return str(chemin)


def test_load_config_valide(tmp_path):
    chemin = _ecrire(tmp_path, """
scan_ms: 100
tags:
- name: a
  dtype: int16
- name: b
  dtype: bool
""")
    cfg = load_config(chemin)
    assert cfg.scan_ms == 100 and len(cfg.tags) == 2
    assert cfg.tags[0].address == 0 and cfg.tags[1].address == 0   # espaces separes


def test_load_config_cle_inconnue(tmp_path):
    chemin = _ecrire(tmp_path, """
tags:
- name: a
  dtype: int16
  machine_a_cafe: true
""")
    with pytest.raises(ValueError, match="machine_a_cafe"):
        load_config(chemin)


def test_load_config_section_inconnue(tmp_path):
    chemin = _ecrire(tmp_path, """
tags: [{name: a}]
modbus:
  port: 502
  turbo: oui
""")
    with pytest.raises(ValueError, match="turbo"):
        load_config(chemin)


def test_load_config_duplique(tmp_path):
    chemin = _ecrire(tmp_path, """
tags:
- name: a
- name: a
""")
    with pytest.raises(ValueError, match="duplique"):
        load_config(chemin)


def test_load_config_vide(tmp_path):
    with pytest.raises(ValueError, match="Aucun tag"):
        load_config(_ecrire(tmp_path, "scan_ms: 200\n"))


def test_load_config_nom_invalide(tmp_path):
    with pytest.raises(ValueError, match="identifiant"):
        load_config(_ecrire(tmp_path, "tags: [{name: '2+2'}]\n"))


# ==========================================
# Authentification de l'IHM
# ==========================================


def _basic(nom: str, mdp: str) -> str:
    return "Basic " + base64.b64encode(f"{nom}:{mdp}".encode()).decode()


def test_auth_sans_utilisateurs_acces_libre():
    assert verifier_auth(None, {}) == "anonyme"


def test_auth_utilisateurs():
    users = {"alice": "lapin", "bob": "chou"}
    assert verifier_auth(_basic("alice", "lapin"), users) == "alice"
    assert verifier_auth(_basic("bob", "chou"), users) == "bob"
    assert verifier_auth(_basic("alice", "canard"), users) is None
    assert verifier_auth(_basic("carol", "lapin"), users) is None
    assert verifier_auth(None, users) is None
    assert verifier_auth("Basic !!!base64-invalide", users) is None


# ==========================================
# Client OIDC (Keycloak...)
# ==========================================


def _oauth_cfg(**sur):
    base = {"issuer_url": "https://kc.exemple/realms/atelier",
            "client_id": "simulateur", "client_secret": "s3cret",
            "redirect_uri": "http://pc-atelier:8080/callback"}
    base.update(sur)
    return base


def test_oauth_champs_manquants():
    from simulator.oauth_client import OauthClient
    with pytest.raises(ValueError, match="client_secret"):
        OauthClient({**_oauth_cfg(), "client_secret": ""})


def test_oauth_etat_a_usage_unique():
    from simulator.oauth_client import OauthClient
    client = OauthClient(_oauth_cfg())
    etat = client.nouvel_etat()
    assert client.verifier_etat(etat)
    assert not client.verifier_etat(etat)          # usage unique
    assert not client.verifier_etat("inventé")


def test_oauth_sessions():
    from simulator.oauth_client import OauthClient
    client = OauthClient(_oauth_cfg())
    jeton = client.ouvrir_session("alice")
    assert client.utilisateur(jeton) == "alice"
    assert client.utilisateur("faux") is None
    client.fermer_session(jeton)
    assert client.utilisateur(jeton) is None


def test_oauth_url_connexion():
    from simulator.oauth_client import OauthClient
    client = OauthClient(_oauth_cfg())
    client._decouverte = {"authorization_endpoint": "https://kc.exemple/auth"}
    url = client.url_connexion("etat123")
    assert url.startswith("https://kc.exemple/auth?")
    assert "client_id=simulateur" in url and "state=etat123" in url
    assert "redirect_uri=http%3A%2F%2Fpc-atelier" in url


def test_decoder_jwt():
    from simulator.oauth_client import decoder_jwt
    import base64
    import json
    corps = base64.urlsafe_b64encode(
        json.dumps({"preferred_username": "alice"}).encode()).decode().rstrip("=")
    assert decoder_jwt("x." + corps + ".y")["preferred_username"] == "alice"
    with pytest.raises(ValueError):
        decoder_jwt("pas-un-jwt")


def test_load_config_oauth_incomplet(tmp_path):
    chemin = _ecrire(tmp_path, """
tags: [{name: a}]
web:
  enabled: true
  auth_mode: oauth
  oauth: {client_id: sim}
""")
    with pytest.raises(ValueError, match="issuer_url"):
        load_config(chemin)


def test_load_config_auth_mode_invalide(tmp_path):
    chemin = _ecrire(tmp_path, """
tags: [{name: a}]
web: {auth_mode: turbo}
""")
    with pytest.raises(ValueError, match="auth_mode"):
        load_config(chemin)


# ==========================================
# Encodage S7 (big-endian, comme l'automate)
# ==========================================


def test_encodage_s7_big_endian():
    db = bytearray(16)
    struct.pack_into(">f", db, 0, 23.5)
    assert db[0:4] == struct.pack(">f", 23.5)
