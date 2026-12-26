"""
Outils de sécurité
------------------
- Limiteur : nombre maximum d'actions par personne sur une durée
- AdaptateurPublic : connexions sortantes vers Internet seulement, jamais vers le
  réseau interne de l'hébergeur (une playlist piégée pourrait essayer d'y mener)
- type_sans_danger : le relais ne renvoie jamais une page web, seulement des médias
"""

import ipaddress
import threading
import time

from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError


class Limiteur:
    """Au plus `maximum` actions par clé pendant `duree` secondes (gardé en mémoire)."""

    def __init__(self, maximum, duree):
        self.maximum, self.duree = maximum, duree
        self._dates = {}
        self._verrou = threading.Lock()

    def prendre(self, cle):
        """Compte une action. Renvoie False si la limite est déjà atteinte."""
        maintenant = time.monotonic()
        with self._verrou:
            if len(self._dates) > 10_000:  # on oublie les anciens pour ne pas remplir la mémoire
                self._dates = {c: d for c, d in self._dates.items() if maintenant - d[-1] < self.duree}
            dates = [d for d in self._dates.get(cle, []) if maintenant - d < self.duree]
            permis = len(dates) < self.maximum
            if permis:
                dates.append(maintenant)
            if dates:
                self._dates[cle] = dates
            return permis

    def rendre(self, cle):
        """Annule la dernière action comptée (ex. le code était bon)."""
        with self._verrou:
            dates = self._dates.get(cle)
            if dates:
                dates.pop()
                if not dates:
                    del self._dates[cle]


def adresse_publique(ip):
    adresse = ipaddress.ip_address(ip.split("%")[0])
    adresse = getattr(adresse, "ipv4_mapped", None) or adresse
    return adresse.is_global and not adresse.is_multicast


def _verifier(connexion, prise):
    # On regarde l'adresse réellement jointe : un nom de domaine trompeur ne passe pas
    if not adresse_publique(prise.getpeername()[0]):
        prise.close()
        raise NewConnectionError(connexion, "adresse interne refusée")
    return prise


class _ConnexionHTTP(HTTPConnection):
    def _new_conn(self):
        return _verifier(self, super()._new_conn())


class _ConnexionHTTPS(HTTPSConnection):
    def _new_conn(self):
        return _verifier(self, super()._new_conn())


class _PoolHTTP(HTTPConnectionPool):
    ConnectionCls = _ConnexionHTTP


class _PoolHTTPS(HTTPSConnectionPool):
    ConnectionCls = _ConnexionHTTPS


class AdaptateurPublic(HTTPAdapter):
    """Adaptateur « requests » qui refuse les adresses internes, même après une redirection."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _PoolHTTP, "https": _PoolHTTPS}


TYPES_MEDIA = {"application/vnd.apple.mpegurl", "application/x-mpegurl", "application/octet-stream",
               "application/mp4", "text/vtt"}


def type_sans_danger(type_recu):
    """Garde les types vidéo / audio ; tout le reste (HTML, SVG…) devient un fichier neutre."""
    type_mime = (type_recu or "").split(";")[0].strip().lower()
    if type_mime.startswith(("video/", "audio/")) or type_mime in TYPES_MEDIA:
        return type_mime
    return "application/octet-stream"
