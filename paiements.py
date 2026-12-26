"""
TV'ON+ : comptes, abonnements et paiement Jèko
----------------------------------------------
- Compte = numéro de téléphone + code PIN (4 chiffres) : on retrouve son
  abonnement sur n'importe quel appareil.
- Paiement « Jèko Checkout » : le client est envoyé sur la page Jèko (Wave,
  Orange Money, MTN, Moov, Djamo), puis revient sur le site.
- Un paiement n'est JAMAIS validé à partir de ce que dit le navigateur :
  uniquement par le webhook signé de Jèko, ou en interrogeant Jèko directement.
- Paiements uniques : aucun prélèvement automatique.

Variables d'environnement (le paiement est désactivé tant qu'elles manquent) :
  JEKO_API_KEY, JEKO_API_KEY_ID, JEKO_STORE_ID, JEKO_WEBHOOK_SECRET
"""

import hashlib
import hmac
import os
import re
import secrets
import threading
import time

import requests
from flask import Blueprint, jsonify, redirect, request, session

import base
from securite import Limiteur

# ---------- Offres (prix en FCFA) ----------
# « jour » sert à afficher le prix ramené à la journée : c'est lui que l'on met en avant.
OFFRES = {
    "jour":    {"nom": "Pass 24 h",  "prix": 500,  "duree": 1 * 86400,  "jours": 1},
    "semaine": {"nom": "Semaine",    "prix": 2500, "duree": 7 * 86400,  "jours": 7},
    "mois":    {"nom": "Mois",       "prix": 7500, "duree": 30 * 86400, "jours": 30},
}
OFFRE_CONSEILLEE = "mois"

METHODES = {
    "wave": "Wave",
    "orange": "Orange Money",
    "mtn": "MTN MoMo",
    "moov": "Moov Money",
    "djamo": "Djamo",
}

# Catégories iptv-org réservées à TV'ON+ (le reste est gratuit)
CATEGORIES_PREMIUM = {"movies", "series", "sports", "kids", "animation", "entertainment",
                      "comedy", "documentary", "animé"}

# (modifiable uniquement pour les tests locaux avec une fausse API Jèko)
JEKO_API = os.environ.get("JEKO_API_URL", "https://api.jeko.africa/partner_api")
JEKO_CLE = os.environ.get("JEKO_API_KEY", "")
JEKO_CLE_ID = os.environ.get("JEKO_API_KEY_ID", "")
JEKO_MAGASIN = os.environ.get("JEKO_STORE_ID", "")
JEKO_SECRET_WEBHOOK = os.environ.get("JEKO_WEBHOOK_SECRET", "")

PAIEMENT_ACTIF = all([JEKO_CLE, JEKO_CLE_ID, JEKO_MAGASIN, JEKO_SECRET_WEBHOOK])
# Sécurité : chez un hébergeur (Heroku, Render), sans base PostgreSQL les abonnements
# seraient effacés au redémarrage -> paiement coupé, tout reste gratuit.
EN_LIGNE = bool(os.environ.get("DYNO") or os.environ.get("RENDER"))
BASE_MANQUANTE = PAIEMENT_ACTIF and EN_LIGNE and not base.POSTGRES
if BASE_MANQUANTE:
    PAIEMENT_ACTIF = False

ESSAIS_PIN_MAX = 5                # erreurs de PIN autorisées…
BLOCAGE_PIN = 15 * 60             # … avant 15 min de blocage
LIMITE_PIN = Limiteur(ESSAIS_PIN_MAX, BLOCAGE_PIN)  # par numéro
# Par adresse IP : large, car beaucoup d'abonnés mobiles partagent la même adresse
LIMITE_PIN_IP = Limiteur(30, BLOCAGE_PIN)
LIMITE_CREATION_IP = Limiteur(20, 3600)
LIMITE_PAYER = Limiteur(10, 10 * 60)                # demandes de paiement par compte
_abonnes_recents = {}             # {id: (vérifié à, fin de l'abonnement)}

bp = Blueprint("paiements", __name__)


# ---------- Outils ----------
def normaliser_telephone(texte):
    """« 07 07 12 34 56 », « +225 0707123456 » -> « +2250707123456 ». None si invalide."""
    if not isinstance(texte, str) or len(texte) > 40:
        return None
    chiffres = re.sub(r"[^0-9]", "", texte)
    if (texte or "").strip().startswith("+") or chiffres.startswith("00"):
        chiffres = chiffres[2:] if chiffres.startswith("00") else chiffres
    elif len(chiffres) == 10:
        chiffres = "225" + chiffres  # numéro ivoirien sans indicatif
    if not 10 <= len(chiffres) <= 15:
        return None
    return "+" + chiffres


def hacher_pin(pin, sel=None):
    sel = sel or secrets.token_hex(16)
    empreinte = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(sel), 200_000).hex()
    return f"{sel}${empreinte}"


def pin_correct(pin, stocke):
    sel, _, empreinte = stocke.partition("$")
    return hmac.compare_digest(hacher_pin(pin, sel).partition("$")[2], empreinte)


def pin_valide(pin):
    return isinstance(pin, str) and re.fullmatch(r"[0-9]{4}", pin) is not None


def utilisateur_courant():
    identifiant = session.get("uid")
    if not identifiant:
        return None
    return base.executer("SELECT * FROM utilisateurs WHERE id = ?", (identifiant,), un=True)


def est_premium(utilisateur=None):
    """Vrai si le visiteur a accès à TV'ON+ (toujours vrai tant que le paiement est désactivé)."""
    if not PAIEMENT_ACTIF:
        return True
    utilisateur = utilisateur if utilisateur is not None else utilisateur_courant()
    return bool(utilisateur) and utilisateur["premium_jusqu_a"] > time.time()


def acces_relais_premium():
    """Comme est_premium(), mais garde un « oui » 60 s : le lecteur demande un fichier
    toutes les quelques secondes, inutile d'interroger la base à chaque fois."""
    if not PAIEMENT_ACTIF:
        return True
    identifiant, maintenant = session.get("uid"), time.time()
    verifie, fin = _abonnes_recents.get(identifiant, (0, 0))
    if maintenant - verifie < 60 and fin > maintenant:
        return True
    utilisateur = utilisateur_courant()
    if not utilisateur or not est_premium(utilisateur):
        _abonnes_recents.pop(identifiant, None)
        return False
    _abonnes_recents[identifiant] = (maintenant, utilisateur["premium_jusqu_a"])
    return True


def chaine_premium(chaine):
    categories = {c.strip().lower() for c in chaine.get("categorie", "").split(";")}
    return bool(categories & CATEGORIES_PREMIUM)


def profil(utilisateur):
    if not utilisateur:
        return None
    return {"telephone": utilisateur["telephone"],
            "premium_jusqu_a": utilisateur["premium_jusqu_a"],
            "premium": est_premium(utilisateur)}


def json_requis():
    """Les actions sensibles n'acceptent que du JSON (protège contre les formulaires d'autres sites)."""
    return request.is_json and isinstance(request.get_json(silent=True), dict)


# ---------- Jèko ----------
def entetes_jeko():
    return {"X-API-KEY": JEKO_CLE, "X-API-KEY-ID": JEKO_CLE_ID, "Content-Type": "application/json"}


def jeko_creer_paiement(reference, montant, methode, adresse_retour):
    reponse = requests.post(f"{JEKO_API}/payment_requests", headers=entetes_jeko(), timeout=20, json={
        "storeId": JEKO_MAGASIN,
        "amountCents": montant * 100,     # Jèko compte en centimes : 100 F = 10000
        "currency": "XOF",
        "reference": reference,
        "paymentDetails": {
            "type": "redirect",
            "data": {
                "paymentMethod": methode,
                "successUrl": f"{adresse_retour}?ref={reference}",
                "errorUrl": f"{adresse_retour}?ref={reference}&echec=1",
            },
        },
    })
    donnees = reponse.json() if reponse.content else {}
    if reponse.status_code >= 300:
        raise RuntimeError(donnees.get("id") or f"HTTP {reponse.status_code}")
    return donnees


def jeko_statut(jeko_id):
    reponse = requests.get(f"{JEKO_API}/payment_requests/{jeko_id}", headers=entetes_jeko(), timeout=15)
    if reponse.status_code >= 300:
        return None
    return reponse.json()


def activer(paiement):
    """Paiement confirmé : on prolonge l'abonnement (une seule fois par paiement)."""
    maintenant = time.time()
    duree = float(OFFRES[paiement["offre"]]["duree"])
    # Une seule transaction : le paiement n'est marqué « réussi » que si l'abonnement est
    # bien prolongé. Si le serveur coupe au milieu, il reste « en cours » et sera repris.
    with base.transaction() as sql:
        active = sql("UPDATE paiements SET statut = 'success', paye_le = ? "
                     "WHERE id = ? AND statut != 'success'", (maintenant, paiement["id"])).rowcount
        if not active:
            return  # déjà activé (webhook reçu deux fois, ou vérification en même temps)
        # Si l'abonnement court encore, on ajoute la durée à la suite : rien n'est perdu.
        # Calcul fait par la base : deux paiements simultanés s'additionnent correctement.
        prolonge = sql("UPDATE utilisateurs SET premium_jusqu_a = "
                       "CASE WHEN premium_jusqu_a > ? THEN premium_jusqu_a ELSE ? END + ? WHERE id = ?",
                       (maintenant, maintenant, duree, paiement["utilisateur_id"])).rowcount
        if prolonge != 1:
            raise RuntimeError(f"compte introuvable pour le paiement {paiement['reference']}")
    print(f"[paiement] {paiement['reference']} payé : {paiement['offre']}", flush=True)


def verifier_aupres_de_jeko(paiement):
    """Demande directement à Jèko où en est un paiement (si le webhook s'est perdu)."""
    if paiement["statut"] != "pending" or not paiement["jeko_id"]:
        return paiement
    base.executer("UPDATE paiements SET verifie_le = ? WHERE id = ?", (time.time(), paiement["id"]))
    etat = jeko_statut(paiement["jeko_id"])
    if not etat:
        return paiement
    if etat.get("status") == "success":
        activer(paiement)
    elif etat.get("status") == "error":
        base.executer("UPDATE paiements SET statut = 'error' WHERE id = ? AND statut = 'pending'",
                      (paiement["id"],))
    return base.executer("SELECT * FROM paiements WHERE id = ?", (paiement["id"],), un=True)


def reconciliation():
    """Tâche de fond : revérifie les paiements restés « en cours » (webhook perdu, client parti…)."""
    while True:
        time.sleep(60)
        try:
            en_attente = base.executer(
                "SELECT * FROM paiements WHERE statut = 'pending' AND cree_le > ? AND verifie_le < ?",
                (time.time() - 24 * 3600, time.time() - 120), tous=True)
            for paiement in en_attente:
                verifier_aupres_de_jeko(paiement)
        except Exception as erreur:
            print(f"[paiement] réconciliation : {erreur}", flush=True)


# ---------- Routes : compte ----------
@bp.route("/api/compte")
def api_compte():
    return jsonify({
        "paiement_actif": PAIEMENT_ACTIF,
        "utilisateur": profil(utilisateur_courant()),
        "offres": [{"code": code, **{k: v for k, v in o.items() if k != "duree"}}
                   for code, o in OFFRES.items()],
        "offre_conseillee": OFFRE_CONSEILLEE,
        "methodes": [{"code": c, "nom": n} for c, n in METHODES.items()],
    })


@bp.route("/api/compte/connexion", methods=["POST"])
def api_connexion():
    """Se connecte, ou crée le compte s'il n'existe pas encore (creer=true)."""
    if not json_requis():
        return jsonify({"erreur": "Requête invalide"}), 400
    donnees = request.get_json()
    telephone = normaliser_telephone(donnees.get("telephone"))
    pin = donnees.get("pin")
    if not telephone:
        return jsonify({"erreur": "Numéro de téléphone invalide"}), 400
    if not pin_valide(pin):
        return jsonify({"erreur": "Le code doit avoir 4 chiffres"}), 400
    ip = request.remote_addr or ""

    utilisateur = base.executer("SELECT * FROM utilisateurs WHERE telephone = ?", (telephone,), un=True)
    if utilisateur is None:
        if not donnees.get("creer"):
            return jsonify({"erreur": "Aucun compte avec ce numéro", "inconnu": True}), 404
        if not LIMITE_CREATION_IP.prendre(ip):
            return jsonify({"erreur": "Trop de comptes créés. Réessaie dans une heure."}), 429
        utilisateur = base.executer(
            "INSERT INTO utilisateurs (telephone, pin_hash, cree_le) VALUES (?, ?, ?) "
            "ON CONFLICT (telephone) DO NOTHING RETURNING *",
            (telephone, hacher_pin(pin), time.time()), un=True)
        if utilisateur is None:  # compte créé au même instant par une autre demande
            return jsonify({"erreur": "Réessaie dans un instant."}), 409
    else:
        # L'essai est compté AVANT de vérifier le code : envoyer beaucoup de demandes
        # en même temps ne permet pas de dépasser la limite
        if not LIMITE_PIN_IP.prendre(ip):
            return jsonify({"erreur": "Trop d'essais. Réessaie dans 15 minutes."}), 429
        if not LIMITE_PIN.prendre(telephone):
            return jsonify({"erreur": "Trop d'essais. Réessaie dans 15 minutes."}), 429
        if not pin_correct(pin, utilisateur["pin_hash"]):
            return jsonify({"erreur": "Code incorrect"}), 401
        LIMITE_PIN.rendre(telephone)
        LIMITE_PIN_IP.rendre(ip)

    session.clear()
    session.permanent = True
    session["uid"] = utilisateur["id"]
    return jsonify({"utilisateur": profil(utilisateur)})


@bp.route("/api/compte/deconnexion", methods=["POST"])
def api_deconnexion():
    session.clear()
    return jsonify({"ok": True})


# ---------- Routes : paiement ----------
@bp.route("/api/payer", methods=["POST"])
def api_payer():
    if not PAIEMENT_ACTIF:
        return jsonify({"erreur": "Le paiement n'est pas encore disponible"}), 503
    if not json_requis():
        return jsonify({"erreur": "Requête invalide"}), 400
    utilisateur = utilisateur_courant()
    if not utilisateur:
        return jsonify({"erreur": "Connecte-toi d'abord", "connexion": True}), 401
    donnees = request.get_json()
    offre, methode = donnees.get("offre"), donnees.get("methode")
    if not isinstance(offre, str) or not isinstance(methode, str) \
            or offre not in OFFRES or methode not in METHODES:
        return jsonify({"erreur": "Offre ou moyen de paiement inconnu"}), 400
    if not LIMITE_PAYER.prendre(utilisateur["id"]):
        return jsonify({"erreur": "Trop de demandes. Réessaie dans quelques minutes."}), 429

    reference = f"TVON-{utilisateur['id']}-{int(time.time())}-{secrets.token_hex(3)}"
    montant = OFFRES[offre]["prix"]
    paiement = base.executer(
        "INSERT INTO paiements (reference, utilisateur_id, offre, montant, methode, statut, cree_le) "
        "VALUES (?, ?, ?, ?, ?, 'pending', ?) RETURNING *",
        (reference, utilisateur["id"], offre, montant, methode, time.time()), un=True)
    try:
        reponse = jeko_creer_paiement(reference, montant, methode, request.host_url + "paiement/retour")
    except (requests.RequestException, RuntimeError, ValueError) as erreur:
        base.executer("UPDATE paiements SET statut = 'error' WHERE id = ?", (paiement["id"],))
        print(f"[paiement] création refusée par Jèko : {erreur}", flush=True)
        return jsonify({"erreur": "Le paiement n'a pas pu démarrer. Réessaie dans un instant."}), 502
    base.executer("UPDATE paiements SET jeko_id = ? WHERE id = ?", (reponse.get("id"), paiement["id"]))
    return jsonify({"redirection": reponse.get("redirectUrl"), "reference": reference})


@bp.route("/paiement/retour")
def paiement_retour():
    """Le client revient de la page Jèko : on le renvoie sur le site, qui vérifie le paiement."""
    reference = re.sub(r"[^A-Za-z0-9-]", "", request.args.get("ref", ""))[:100]
    return redirect(f"/?paiement={reference}")


@bp.route("/api/paiement/<reference>")
def api_paiement(reference):
    """Où en est mon paiement ? (on ne croit jamais l'URL de retour : on vérifie)."""
    utilisateur = utilisateur_courant()
    paiement = base.executer("SELECT * FROM paiements WHERE reference = ?", (reference,), un=True)
    if not utilisateur or not paiement or paiement["utilisateur_id"] != utilisateur["id"]:
        return jsonify({"erreur": "Paiement introuvable"}), 404
    # Pas encore confirmé par le webhook : on demande à Jèko (au plus toutes les 5 s)
    if paiement["statut"] == "pending" and time.time() - paiement["verifie_le"] > 5:
        try:
            paiement = verifier_aupres_de_jeko(paiement)
        except requests.RequestException:
            pass
    utilisateur = utilisateur_courant()
    return jsonify({"statut": paiement["statut"], "offre": OFFRES[paiement["offre"]]["nom"],
                    "utilisateur": profil(utilisateur)})


@bp.route("/webhooks/jeko", methods=["POST"])
def webhook_jeko():
    """Jèko nous prévient qu'une transaction est terminée. Signature vérifiée obligatoirement."""
    corps = request.get_data()  # le texte brut, exactement comme reçu (nécessaire pour la signature)
    attendu = hmac.new(JEKO_SECRET_WEBHOOK.encode(), corps, hashlib.sha256).hexdigest()
    signature = request.headers.get("Jeko-Signature", "").strip().lower()
    if not JEKO_SECRET_WEBHOOK or not hmac.compare_digest(attendu.encode(), signature.encode()):
        return jsonify({"erreur": "signature invalide"}), 401

    if request.headers.get("Jeko-Event") != "TRANSACTION_COMPLETED":
        return jsonify({"ok": True})  # événement qui ne nous concerne pas
    transaction = request.get_json(silent=True) or {}
    details = transaction.get("transactionDetails") or {}
    paiement = base.executer("SELECT * FROM paiements WHERE reference = ?",
                             (details.get("reference") or "",), un=True)
    if not paiement:
        return jsonify({"ok": True})  # paiement d'une autre boutique / inconnu
    montant = (transaction.get("amount") or {}).get("amount")
    if transaction.get("status") == "success" and montant in (paiement["montant"] * 100, paiement["montant"]):
        activer(paiement)
    elif transaction.get("status") == "success":
        print(f"[paiement] montant inattendu pour {paiement['reference']} : {montant}", flush=True)
    return jsonify({"ok": True})


def demarrer():
    """À appeler au lancement du serveur."""
    base.preparer_tables()
    if PAIEMENT_ACTIF:
        threading.Thread(target=reconciliation, daemon=True).start()
        print("[paiement] TV'ON+ actif (Jèko configuré)", flush=True)
    elif BASE_MANQUANTE:
        print("[paiement] DÉSACTIVÉ : clés Jèko présentes mais pas de base PostgreSQL "
              "(DATABASE_URL). Ajoute Heroku Postgres.", flush=True)
    else:
        print("[paiement] désactivé : clés Jèko absentes, toutes les chaînes sont gratuites", flush=True)
