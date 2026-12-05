"""
Cache partagé en mémoire pour le relais
---------------------------------------
Quand 100 personnes regardent la même chaîne, elles demandent toutes les mêmes
morceaux de vidéo. Sans cache, le serveur les téléchargerait 100 fois.

Ici :
- le premier visiteur qui demande un morceau le télécharge (le « meneur ») ;
- ceux qui le demandent PENDANT ce téléchargement attendent simplement le résultat ;
- ceux qui le demandent APRÈS le reçoivent directement depuis la mémoire.

La mémoire utilisée est limitée : quand elle est pleine, on oublie les morceaux
les moins récemment utilisés.
"""

import threading
import time
from collections import OrderedDict


class CachePartage:
    def __init__(self, max_octets, max_element):
        self.max_octets = max_octets      # taille totale maximum du cache
        self.max_element = max_element    # au-delà, un élément n'est pas gardé
        self._verrou = threading.Lock()
        self._elements = OrderedDict()    # cle -> (expiration, taille, valeur)
        self._en_cours = {}               # cle -> téléchargement en cours
        self._octets = 0
        self.stats = {"depuis_cache": 0, "telechargements": 0, "attentes_partagees": 0}

    def obtenir(self, cle, charger, attente_max=30):
        """Renvoie la valeur de `cle`, en appelant charger() une seule fois pour tout le monde.

        charger() doit renvoyer (valeur, taille_en_octets, duree_de_vie_en_secondes).
        Une durée de 0 = ne pas garder (mais les visiteurs en attente en profitent quand même).
        Les erreurs de charger() sont transmises à tous ceux qui attendaient.
        """
        with self._verrou:
            element = self._elements.get(cle)
            if element and element[0] > time.monotonic():
                self._elements.move_to_end(cle)
                self.stats["depuis_cache"] += 1
                return element[2]
            if element:
                self._retirer(cle)
            vol = self._en_cours.get(cle)
            meneur = vol is None
            if meneur:
                vol = self._en_cours[cle] = {"fini": threading.Event(), "valeur": None, "erreur": None}
                self.stats["telechargements"] += 1
            else:
                self.stats["attentes_partagees"] += 1

        if not meneur:
            if not vol["fini"].wait(attente_max):
                raise TimeoutError("téléchargement partagé trop long")
            if vol["erreur"] is not None:
                raise vol["erreur"]
            return vol["valeur"]

        try:
            valeur, taille, duree = charger()
            vol["valeur"] = valeur
            if duree > 0 and taille <= self.max_element:
                with self._verrou:
                    self._ajouter(cle, valeur, taille, duree)
            return valeur
        except Exception as erreur:
            vol["erreur"] = erreur
            raise
        finally:
            with self._verrou:
                self._en_cours.pop(cle, None)
            vol["fini"].set()

    # --- à appeler avec le verrou pris ---
    def _ajouter(self, cle, valeur, taille, duree):
        if cle in self._elements:
            self._retirer(cle)
        self._elements[cle] = (time.monotonic() + duree, taille, valeur)
        self._octets += taille
        while self._octets > self.max_octets and self._elements:
            self._retirer(next(iter(self._elements)))  # le moins récemment utilisé

    def _retirer(self, cle):
        _, taille, _ = self._elements.pop(cle)
        self._octets -= taille

    def etat(self):
        with self._verrou:
            total = self.stats["depuis_cache"] + self.stats["attentes_partagees"] + self.stats["telechargements"]
            economises = self.stats["depuis_cache"] + self.stats["attentes_partagees"]
            return {
                **self.stats,
                "elements": len(self._elements),
                "memoire_mo": round(self._octets / 1e6, 1),
                "memoire_max_mo": round(self.max_octets / 1e6),
                "taux_economise": f"{100 * economises / total:.0f}%" if total else "—",
            }
