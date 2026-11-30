"""IHM web (bibliotheque standard uniquement) : visualisation des tags,
pilotage manuel, ajout / suppression de variables et details de connexion."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import math
import sys
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

from . import audit, generators

log = logging.getLogger("web")

# Correspondance type interne -> data_type Telegraf
TELEGRAF_TYPES = {
    "int16": "INT16", "uint16": "UINT16",
    "int32": "INT32", "uint32": "UINT32",
    "float32": "FLOAT32-IEEE", "float64": "FLOAT64-IEEE",
}


def byte_order(words: int, word_order: str) -> str:
    big = not str(word_order).lower().startswith("little")
    if words <= 1:
        return "AB" if big else "BA"
    if words == 2:
        return "ABCD" if big else "CDAB"
    return "ABCDEFGH" if big else "GHEFCDAB"


def telegraf_config(state: dict) -> str:
    """Genere la section [[inputs.modbus]] correspondant a tous les tags."""
    mb = state.get("servers", {}).get("modbus") or {}
    host = mb.get("host") or "0.0.0.0"
    if host in ("0.0.0.0", ""):
        host = "IP_DU_PC"
    order = mb.get("word_order", "big")

    lines = [
        "# Genere par le simulateur DataTest.",
        "# A coller dans /etc/telegraf/telegraf.conf",
        "",
        "[[inputs.modbus]]",
        '  name = "simulateur"',
        f'  controller = "tcp://{host}:{mb.get("port", 502)}"',
        f'  device_id = {mb.get("unit_id", 1)}',
        '  timeout = "1s"',
        '  interval = "5s"',
        '  configuration_type = "register"',
        "  input_registers = []",
        "  discrete_inputs = []",
        "",
    ]

    coils = [t for t in state["tags"] if t["modbus"] and t["dtype"] == "bool"]
    regs = [t for t in state["tags"] if t["modbus"] and t["dtype"] != "bool"]

    if coils:
        lines.append("  # --- Booleens (coils, FC1) ---")
        for t in coils:
            lines += [
                "  [[inputs.modbus.coils]]",
                f'    name = "{t["name"]}"',
                f'    address = [{t["address"]}]',
                "",
            ]
    else:
        lines += ["  coils = []", ""]

    if regs:
        lines.append("  # --- Valeurs numeriques (holding registers, FC3) ---")
        for t in regs:
            addrs = ", ".join(str(t["address"] + i) for i in range(t["words"]))
            scale = 1.0 / t["scale"] if t.get("scale") else 1.0
            lines += [
                "  [[inputs.modbus.holding_registers]]",
                f'    name = "{t["name"]}"',
                f"    address = [{addrs}]",
                f'    byte_order = "{byte_order(t["words"], order)}"',
                f'    data_type = "{TELEGRAF_TYPES.get(t["dtype"], "UINT16")}"',
                f"    scale = {scale:g}",
                "",
            ]
    return "\n".join(lines) + "\n" + telegraf_s7(state)


S7_CODE = {"bool": "X", "int16": "I", "uint16": "W", "int32": "DI",
           "uint32": "DW", "float32": "R", "float64": "LR"}


def telegraf_s7(state: dict) -> str:
    """Genere la section [[inputs.s7comm]] correspondant a tous les tags."""
    s7 = state.get("servers", {}).get("s7") or {}
    if not s7:
        return ""
    host = s7.get("host") or ""
    if host in ("0.0.0.0", ""):
        host = "IP_DU_PC"
    db = s7.get("db_number", 1)

    fields = []
    for t in state["tags"]:
        if not t.get("s7") or t.get("s7_offset") is None:
            continue
        if t["dtype"] == "bool":
            addr = f"DB{db}.X{t['s7_offset']}.{t['s7_bit']}"
        else:
            addr = f"DB{db}.{S7_CODE.get(t['dtype'], 'W')}{t['s7_offset']}"
        fields.append(f'    {{ name="{t["name"]}", address="{addr}" }},')

    if not fields:
        return ""
    return "\n".join([
        "",
        "# --- S7comm (le PC se fait passer pour un automate Siemens) ---",
        "[[inputs.s7comm]]",
        f'  server = "{host}:{s7.get("port", 102)}"',
        f'  rack = {s7.get("rack", 0)}',
        f'  slot = {s7.get("slot", 1)}',
        '  timeout = "10s"',
        '  interval = "5s"',
        "",
        "  [[inputs.s7comm.metric]]",
        '    name = "simulateur_s7"',
        "    fields = [",
        *fields,
        "    ]",
        "",
    ])


def _charger_page() -> str:
    """Charge la page de l'IHM depuis page.html, livré avec le paquet."""
    chemin = Path(__file__).with_name("page.html")
    return chemin.read_text(encoding="utf-8")


PAGE = _charger_page()


def verifier_auth(entete: str | None, users: Dict[str, str]) -> str | None:
    """Utilisateur autorise d'apres un en-tete HTTP Authorization Basic.

    ``users`` est le dict {nom: mot de passe} de la configuration ; vide =
    acces libre, l'operateur est alors « anonyme ». Renvoie None si refusé.
    Comparaison en temps constant pour ne pas fuiter la longueur ni le
    contenu par le timing.
    """
    if not users:
        return "anonyme"
    if not entete or not entete.lower().startswith("basic "):
        return None
    try:
        contenu = base64.b64decode(entete[6:]).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    nom, _, saisi = contenu.partition(":")
    for utilisateur, mot_de_passe in users.items():
        if (hmac.compare_digest(nom, utilisateur)
                and hmac.compare_digest(saisi, mot_de_passe)):
            return utilisateur
    return None


def _clean(obj: Any) -> Any:
    """Remplace les valeurs non serialisables en JSON (NaN, inf) par null."""
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return obj


class _Handler(BaseHTTPRequestHandler):
    engine = None       # injecte par start_web
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # silence les logs d'acces
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: Any) -> None:
        self._send(code, json.dumps(_clean(payload)).encode("utf-8"), "application/json")

    def _autorise(self) -> str | None:
        """Utilisateur autorise, ou None. Modes : basic (HTTP Basic),
        oauth (cookie de session delivre par /callback), aucune."""
        mode = self.engine.cfg.web.auth_mode
        if mode == "aucune":
            return "anonyme"
        if mode == "oauth":
            return self.engine.oauth.utilisateur(self._cookie("sim_session"))
        return verifier_auth(self.headers.get("Authorization"),
                             self.engine.cfg.web.users)

    def _cookie(self, nom: str) -> str | None:
        entete = self.headers.get("Cookie") or ""
        for morceau in entete.split(";"):
            cle, _, valeur = morceau.strip().partition("=")
            if cle == nom:
                return valeur
        return None

    def _rediriger(self, url: str) -> None:
        self.send_response(302)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _refuser(self) -> None:
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Simulateur", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        corps = b"401 acces refuse"
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def _route_oauth(self) -> None:
        """/login, /callback et /logout : uniquement en mode oauth."""
        from urllib.parse import parse_qs, urlparse
        client = self.engine.oauth
        if client is None:
            return self._rediriger("/")
        question = parse_qs(urlparse(self.path).query)
        if self.path.startswith("/login"):
            etat = client.nouvel_etat()
            try:
                return self._rediriger(client.url_connexion(etat))
            except Exception as exc:
                return self._send(502, f"decouverte OIDC impossible : {exc}".encode("utf-8"),
                                  "text/plain; charset=utf-8")
        if self.path.startswith("/callback"):
            etat = (question.get("state") or [""])[0]
            code = (question.get("code") or [""])[0]
            if not code or not client.verifier_etat(etat):
                return self._send(400, b"etat invalide ou expire", "text/plain; charset=utf-8")
            try:
                claims = client.echanger_code(code)
            except Exception as exc:
                return self._send(502, f"echange de code impossible : {exc}".encode("utf-8"),
                                  "text/plain; charset=utf-8")
            nom = (claims.get("preferred_username") or claims.get("email")
                   or claims.get("sub") or "inconnu")
            jeton = client.ouvrir_session(nom)
            audit.tracer(nom, self.client_address[0], "connexion oauth")
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie",
                             f"sim_session={jeton}; HttpOnly; Path=/; "
                             "SameSite=Lax; Max-Age=28800")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        client.fermer_session(self._cookie("sim_session"))
        self.send_response(302)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie", "sim_session=; HttpOnly; Path=/; Max-Age=0")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path.startswith(("/login", "/callback", "/logout")):
            return self._route_oauth()
        if self._autorise() is None:
            if self.engine.cfg.web.auth_mode == "oauth" and self.path in ("/", "/index.html"):
                return self._rediriger("/login")   # navigation -> page de login
            return self._refuser()
        if self.path.startswith("/api/state"):
            self._json(200, self.engine.snapshot())
        elif self.path.startswith("/api/catalog"):
            from .config import REGISTERS
            self._json(200, {
                "generators": generators.catalog(),
                "dtypes": list(REGISTERS.keys()),
            })
        elif self.path.startswith("/api/nmea"):
            try:
                self._json(200, self.engine.nmea_state())
            except KeyError as exc:
                self._json(404, {"error": str(exc).strip("'")})
        elif self.path.startswith("/api/telegraf"):
            text = telegraf_config(self.engine.snapshot())
            self._send(200, text.encode("utf-8"), "text/plain; charset=utf-8")
        elif self.path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        utilisateur = self._autorise()
        if utilisateur is None:
            return self._refuser()
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "JSON invalide"})

        name = body.get("name")
        origine = self.client_address[0]
        action = ""
        try:
            if self.path.startswith("/api/set"):
                result = self.engine.set_value(name, body.get("value"))
                action = f"set {name} = {body.get('value')}"
            elif self.path.startswith("/api/toggle"):
                result = self.engine.toggle(name)
                action = f"toggle {name}"
            elif self.path.startswith("/api/release"):
                result = self.engine.release(name)
                action = f"release {name}"
            elif self.path.startswith("/api/add"):
                result = self.engine.add_tag(body)
                action = f"add {name}"
            elif self.path.startswith("/api/remove"):
                result = self.engine.remove_tag(name)
                action = f"remove {name}"
            elif self.path.startswith("/api/nmea/preview"):
                result = self.engine.nmea_state(
                    modeles=body.get("sentences"), talker=body.get("talker"),
                    positions=body.get("positions"))
            elif self.path.startswith("/api/nmea"):
                result = self.engine.set_nmea(body)
                action = "reglage nmea"
            elif self.path.startswith("/api/save"):
                result = {"path": self.engine.save()}
                action = "sauvegarde config"
            else:
                return self._json(404, {"error": "not found"})
        except KeyError as exc:
            return self._json(404, {"error": str(exc).strip("'")})
        except (ValueError, TypeError) as exc:
            return self._json(400, {"error": str(exc)})
        except OSError as exc:
            return self._json(500, {"error": f"ecriture impossible : {exc}"})
        if action:
            audit.tracer(utilisateur, origine, action)
        self._json(200, result)


class _Serveur(ThreadingHTTPServer):
    """Silence les tracebacks quand un client referme brutalement une
    connexion keep-alive (arrive a chaque rafraichissement de l'IHM)."""

    def handle_error(self, request, client_address):
        exc = sys.exception()
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def start_web(engine, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("Handler", (_Handler,), {"engine": engine})
    httpd = _Serveur((host, port), handler)
    threading.Thread(target=httpd.serve_forever, name="webui", daemon=True).start()
    log.info("IHM web disponible sur http://%s:%s",
             "localhost" if host == "0.0.0.0" else host, port)
    return httpd
