"""Client OIDC minimal, sans dependance (stdlib), pour l'IHM web.

Flux « authorization code » avec Keycloak ou tout fournisseur OIDC standard :
``/login`` redirige vers la page de connexion du fournisseur, ``/callback``
recoit le code, l'echange contre un id_token aupres du fournisseur (appel
serveur a serveur, en TLS) et ouvre une session locale dans un cookie.

La signature du id_token n'est pas verifiee : le jeton est recu en direct, en
TLS, depuis l'endpoint de tokens de l'emetteur — il n'y a pas d'autre source
possible. Pour une exposition internet, mettre un vrai reverse-proxy TLS
(oauth2-proxy, nginx+auth_request) devant le simulateur.
"""

from __future__ import annotations

import base64
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request

DUREE_SESSION = 8 * 3600        # 8 h
DUREE_ETAT = 5 * 60             # l'aller-retour chez le fournisseur


def decoder_jwt(token: str) -> dict:
    """Decode le payload (base64url) d'un JWT, sans verifier la signature."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except Exception as exc:
        raise ValueError(f"id_token illisible : {exc}") from exc
    if not isinstance(claims, dict):
        raise ValueError("id_token sans claims")
    return claims


class OauthClient:
    """Client OIDC : decouverte des endpoints, etats anti-CSRF, sessions."""

    def __init__(self, cfg: dict):
        self.issuer = str(cfg.get("issuer_url", "")).rstrip("/")
        self.client_id = str(cfg.get("client_id", ""))
        self.client_secret = str(cfg.get("client_secret", ""))
        self.redirect_uri = str(cfg.get("redirect_uri", ""))
        self.scopes = str(cfg.get("scopes", "openid email profile"))
        manquants = [champ for champ, valeur in (
            ("issuer_url", self.issuer), ("client_id", self.client_id),
            ("client_secret", self.client_secret),
            ("redirect_uri", self.redirect_uri)) if not valeur]
        if manquants:
            raise ValueError("web.oauth : champs obligatoires manquants : "
                             + ", ".join(manquants))
        self.etats: dict = {}       # etat -> date d'expiration
        self.sessions: dict = {}    # jeton -> (utilisateur, expiration)
        self._verrou = threading.Lock()
        self._decouverte: dict | None = None

    # -- decouverte des endpoints (une seule fois) --------------------------
    def decouvrir(self) -> dict:
        if self._decouverte is None:
            url = self.issuer + "/.well-known/openid-configuration"
            with urllib.request.urlopen(url, timeout=10) as reponse:
                self._decouverte = json.load(reponse)
        return self._decouverte

    def url_connexion(self, etat: str) -> str:
        endpoints = self.decouvrir()
        params = urllib.parse.urlencode({
            "response_type": "code", "client_id": self.client_id,
            "redirect_uri": self.redirect_uri, "scope": self.scopes,
            "state": etat})
        return endpoints["authorization_endpoint"] + "?" + params

    # -- etats anti-CSRF (a usage unique) ------------------------------------
    def nouvel_etat(self) -> str:
        etat = secrets.token_urlsafe(24)
        with self._verrou:
            self._purger(self.etats)
            self.etats[etat] = time.monotonic() + DUREE_ETAT
        return etat

    def verifier_etat(self, etat: str) -> bool:
        with self._verrou:
            return self.etats.pop(etat, None) is not None

    # -- echange du code ------------------------------------------------------
    def echanger_code(self, code: str) -> dict:
        """Echange le code contre un id_token aupres du fournisseur et
        retourne ses claims (preferred_username, email, sub...)."""
        endpoints = self.decouvrir()
        donnees = urllib.parse.urlencode({
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": self.redirect_uri}).encode()
        authent = base64.b64encode(
            f"{self.client_id}:{self.client_secret}".encode()).decode()
        requete = urllib.request.Request(endpoints["token_endpoint"], data=donnees, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": "Basic " + authent})
        with urllib.request.urlopen(requete, timeout=10) as reponse:
            corps = json.load(reponse)
        return decoder_jwt(corps.get("id_token", ""))

    # -- sessions locales ------------------------------------------------------
    def ouvrir_session(self, utilisateur: str) -> str:
        jeton = secrets.token_urlsafe(32)
        with self._verrou:
            self._purger(self.sessions)
            self.sessions[jeton] = (utilisateur, time.monotonic() + DUREE_SESSION)
        return jeton

    def utilisateur(self, jeton: str | None) -> str | None:
        if not jeton:
            return None
        with self._verrou:
            session = self.sessions.get(jeton)
            if session and session[1] < time.monotonic():
                self.sessions.pop(jeton, None)
                session = None
            return session[0] if session else None

    def fermer_session(self, jeton: str | None) -> None:
        if jeton:
            with self._verrou:
                self.sessions.pop(jeton, None)

    # -- interne ---------------------------------------------------------------
    def _purger(self, table: dict) -> None:
        maintenant = time.monotonic()
        for cle in list(table):
            echeance = table[cle]
            if isinstance(echeance, tuple):
                echeance = echeance[1]
            if echeance < maintenant:
                del table[cle]
