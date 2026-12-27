"""
TV'ON - mini serveur IPTV
---------------------------------
1. Télécharge une playlist M3U depuis le dépôt GitHub iptv-org/iptv
2. Analyse (parse) le fichier pour en extraire les chaînes
3. TESTE chaque flux et ne garde que les chaînes qui répondent vraiment
4. Sert une page web avec un lecteur vidéo
5. RELAIS : les chaînes que le navigateur ne peut pas lire directement
   (pas d'autorisation CORS, lien en http, en-têtes spéciaux) passent par notre
   serveur, qui va chercher le flux à leur place. C'est ce qui débloque la
   majorité des chaînes.

Pour durer dans le temps :
- la playlist est retéléchargée régulièrement (iptv-org la met à jour tous les
  jours : les liens morts y sont remplacés), puis revérifiée ;
- une copie est gardée sur le disque (dossier cache/) si GitHub est injoignable ;
- une chaîne qui ne passe pas dans le navigateur est signalée et masquée.

Lancer en local :  python app.py   puis ouvrir http://localhost:5000
En ligne (Render) : gunicorn app:app --workers 1 --threads 16 --timeout 120
"""

import gzip
import hashlib
import hmac
import json
import os
import secrets
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode, urljoin

import requests
from flask import Flask, Response, abort, g, jsonify, redirect, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

import controle
import paiements
from cache_partage import CachePartage
from securite import AdaptateurPublic, Limiteur, type_sans_danger

app = Flask(__name__)
# Sur Render, le site est derrière un relais : on récupère le https et l'adresse IP du visiteur
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0)
# Les fichiers CSS/JS/icônes restent une journée dans le navigateur des visiteurs
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 24 * 3600
# Session (compte TV'ON+) : cookie signé, valable 1 an, invisible pour le JavaScript
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or os.environ.get("CLE_RELAIS") or secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SITE_URL", "").startswith("https")
    or bool(os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("DYNO")),
    PERMANENT_SESSION_LIFETIME=365 * 24 * 3600,
    MAX_CONTENT_LENGTH=64 * 1024,  # nos envois sont minuscules : tout gros envoi est refusé
)
app.register_blueprint(paiements.bp)


@app.before_request
def forcer_https():
    """En ligne, renvoie http:// vers https:// (numéros et codes PIN ne circulent jamais en clair).

    L'en-tête X-Forwarded-Proto est ajouté par l'hébergeur : en local, rien ne change.
    """
    if request.headers.get("X-Forwarded-Proto") == "http" and request.path != "/sante":
        # 308 : comme 301, mais un envoi (POST) reste un envoi
        return redirect(request.url.replace("http://", "https://", 1), code=308)


@app.before_request
def preparer_nonce():
    g.nonce = secrets.token_urlsafe(16)  # autorise uniquement NOTRE script écrit dans la page


@app.after_request
def entetes_securite(reponse):
    if request.path == "/relais":
        # Contenu venu d'ailleurs : même ouvert directement, il ne peut rien exécuter
        regles = "default-src 'none'; sandbox"
    else:
        regles = (
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{g.get('nonce', '')}'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https: http:; "       # logos des chaînes
            "media-src 'self' blob: https:; connect-src 'self' https:; "  # flux directs
            "worker-src 'self' blob:; "                 # hls.js
            "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    reponse.headers["Content-Security-Policy"] = regles
    reponse.headers["X-Content-Type-Options"] = "nosniff"
    reponse.headers["X-Frame-Options"] = "DENY"
    reponse.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.is_secure:
        reponse.headers["Strict-Transport-Security"] = "max-age=15552000"
    if request.path.startswith("/api/compte") or request.path.startswith("/api/paiement"):
        reponse.headers["Cache-Control"] = "no-store"
    return reponse


# Adresse des playlists publiées par iptv-org (une par pays)
URL_PAYS = "https://iptv-org.github.io/iptv/countries/{code}.m3u"
URL_THEME = "https://iptv-org.github.io/iptv/categories/{code}.m3u"
URL_LANGUE = "https://iptv-org.github.io/iptv/languages/{code}.m3u"

# Thèmes proposés dans le menu : chaînes du monde entier, triées par sujet
THEMES = {
    "animation": "Animation & animé",
    "kids": "Enfants",
    "movies": "Films",
    "series": "Séries",
    "sports": "Sport",
    "news": "Infos",
    "music": "Musique",
    "documentary": "Documentaires",
    "entertainment": "Divertissement",
    "comedy": "Comédie",
}

# Langues : toutes les chaînes du monde qui parlent cette langue (les plus grosses listes)
LANGUES = {
    "fra": "Toutes les chaînes en français",
    "eng": "Toutes les chaînes en anglais",
    "ara": "Toutes les chaînes en arabe",
}

# Mots qui reconnaissent une chaîne d'animé japonais (pour le filtre « Animé »)
MOTS_ANIME = ["anime", "animé", "manga", "otaku", "crunchyroll", "hidive", "naruto",
              "one piece", "conan", "pokemon", "pokémon", "dragon ball", "sailor moon",
              "yu-gi-oh", "inazuma", "beyblade", "boruto", "captain tsubasa"]

# Pays proposés dans le menu (code ISO -> nom affiché)
PAYS = {
    "fr": "France",
    "be": "Belgique",
    "ch": "Suisse",
    "ca": "Canada",
    "ma": "Maroc",
    "dz": "Algérie",
    "tn": "Tunisie",
    "sn": "Sénégal",
    "ci": "Côte d'Ivoire",
    "ml": "Mali",
    "bf": "Burkina Faso",
    "bj": "Bénin",
    "tg": "Togo",
    "gn": "Guinée",
    "ne": "Niger",
    "cm": "Cameroun",
    "cg": "Congo",
    "cd": "RD Congo",
    "mg": "Madagascar",
    "ng": "Nigeria",
    "gh": "Ghana",
    "ht": "Haïti",
    "us": "États-Unis",
    "uk": "Royaume-Uni",
    "es": "Espagne",
    "pt": "Portugal",
    "de": "Allemagne",
    "it": "Italie",
    "br": "Brésil",
    "tr": "Turquie",
    "in": "Inde",
}

# Tous les choix possibles du menu -> adresse de la playlist
PLAYLISTS = {
    **{code: URL_PAYS.format(code=code) for code in PAYS},
    **{code: URL_THEME.format(code=code) for code in THEMES},
    **{code: URL_LANGUE.format(code=code) for code in LANGUES},
}

# ---------- Réglages ----------
DOSSIER_CACHE = Path(__file__).parent / "cache"
DOSSIER_CACHE.mkdir(exist_ok=True)
FICHIER_MASQUEES = DOSSIER_CACHE / "masquees.json"

DUREE_VERIFICATION = 6 * 3600      # on revérifie les chaînes toutes les 6 heures
DUREE_MASQUAGE = 3 * 24 * 3600     # une chaîne signalée reste masquée 3 jours
NB_TESTS_EN_PARALLELE = 64         # nombre de chaînes testées en même temps
DELAI = (4, 7)                     # secondes : (connexion, réponse)
VITESSE_CONFORT = 1.2              # en dessous, la chaîne risque de couper
PAUSE_APRES_ECHEC = 5 * 60         # s avant de retenter une liste qui a échoué
SEUIL_SIGNALEMENTS = 3             # signalements avant de masquer une chaîne que le serveur lit bien
# Préparation automatique : le serveur reteste chaque liste un peu AVANT qu'elle expire,
# pour qu'un visiteur ne tombe jamais sur une liste à préparer
MARGE_RENOUVELLEMENT = 45 * 60     # on renouvelle 45 min avant les 6 heures
# Bouton « Retester » : limites communes à tous les visiteurs, pour ne pas surcharger le serveur
DELAI_ENTRE_FORCAGES = 10 * 60     # une même liste est retestée à la demande au plus toutes les 10 min
MAX_VERIFICATIONS = 2              # pas de retest à la demande si 2 listes sont déjà en test
PAUSE_ENTRETIEN = 5 * 60           # le tour des listes est refait toutes les 5 minutes

# Numéro de version des fichiers CSS/JS : force les navigateurs à prendre la nouvelle version
# Empreinte du contenu des fichiers du site : elle change dès qu'un fichier change,
# donc chaque déploiement force les navigateurs à prendre la nouvelle version.
VERSION_FICHIERS = hashlib.sha256(b"".join(
    f.read_bytes() for f in sorted((Path(__file__).parent / "static").glob("*.*"))
)).hexdigest()[:12]

# On se présente comme un navigateur, depuis notre page web.
# Adresse publique du site : variable SITE_URL (Heroku, VPS…), sinon celle fournie
# automatiquement par Render, sinon on est en local.
ORIGINE = (os.environ.get("SITE_URL") or os.environ.get("RENDER_EXTERNAL_URL")
           or "http://localhost:5000").rstrip("/")
ENTETES = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Origin": ORIGINE,
}

# ---------- Réglages pour supporter beaucoup de visiteurs ----------
# Mémoire réservée aux morceaux de vidéo partagés entre visiteurs (modifiable sans toucher au code)
CACHE_RELAIS_MO = int(os.environ.get("CACHE_RELAIS_MO", 200))
DUREE_CACHE_SEGMENT = 120   # s : un morceau de vidéo ne change jamais, on le garde 2 minutes
DUREE_CACHE_PLAYLIST = 2    # s : une playlist en direct change toutes les quelques secondes
MAX_MORCEAU = 16 * 1024 * 1024  # au-delà de 16 Mo, un fichier est transmis sans être gardé

CACHE_RELAIS = CachePartage(CACHE_RELAIS_MO * 1024 * 1024, MAX_MORCEAU)

# Connexions réutilisées vers les serveurs des chaînes (plus rapide qu'une nouvelle à chaque morceau)
SESSION_RELAIS = requests.Session()
SESSION_RELAIS.trust_env = False
_ADAPTATEUR = AdaptateurPublic(pool_connections=50, pool_maxsize=200, max_retries=0)
SESSION_RELAIS.mount("http://", _ADAPTATEUR)
SESSION_RELAIS.mount("https://", _ADAPTATEUR)


def aller_chercher(url, **options):
    """Comme requests.get, mais refuse les adresses internes (tests des chaînes)."""
    session_test = requests.Session()  # neuve : pas de cookies partagés entre les chaînes
    session_test.trust_env = False
    session_test.mount("http://", _ADAPTATEUR)
    session_test.mount("https://", _ADAPTATEUR)
    return session_test.get(url, **options)


# Clé secrète qui signe les liens du relais : sans elle, personne ne peut se servir
# de notre serveur pour télécharger n'importe quoi sur Internet
CLE_RELAIS = os.environ.get("CLE_RELAIS", secrets.token_hex(16)).encode()

# Avancement des vérifications en cours :
#   {code: {"fait": 12, "total": 208, "chaines": [chaînes déjà validées]}}
EN_COURS = {}
VERROU = threading.Lock()
DERNIERS_FORCAGES = {}  # {code: date du dernier retest demandé par un visiteur}

# Ce que les visiteurs ont constaté depuis le démarrage : {url: {adresse IP: lecture réussie ?}}
AVIS = {}
ECHECS = {}  # {code: date du dernier échec} : on ne relance pas une liste en boucle
LIMITE_SIGNALEMENTS = Limiteur(30, 10 * 60)  # par adresse IP
LIMITE_LECTURES = Limiteur(120, 10 * 60)
EN_CONTROLE = set()  # chaînes en train d'être retestées après un signalement


# ---------- 1. Parser la playlist ----------
def parser_m3u(texte):
    """Transforme le texte d'une playlist M3U en liste de chaînes.

    Une chaîne est décrite par deux lignes :
        #EXTINF:-1 tvg-logo="..." group-title="News",Nom de la chaîne
        https://exemple.com/flux.m3u8
    """
    chaines = []
    infos = None  # infos de la ligne #EXTINF en attente de son lien

    for ligne in texte.splitlines():
        ligne = ligne.strip()

        if ligne.startswith("#EXTINF"):
            # Les attributs sont de la forme  cle="valeur"
            attributs = dict(re.findall(r'([\w-]+)="([^"]*)"', ligne))
            # Le nom est tout ce qui suit la dernière virgule
            nom = ligne.rsplit(",", 1)[-1].strip()
            infos = {
                "nom": nom,
                "logo": attributs.get("tvg-logo", ""),
                "categorie": attributs.get("group-title", "") or "Autres",
                # Certaines chaînes exigent un navigateur précis ou une page d'origine
                "ua": attributs.get("http-user-agent", ""),
                "referer": attributs.get("http-referrer", ""),
            }
            # On ajoute la catégorie « Animé » aux chaînes reconnues par leur nom
            if any(mot in nom.lower() for mot in MOTS_ANIME):
                infos["categorie"] += ";Animé"

        elif ligne.startswith("#EXTVLCOPT:") and infos:
            # Options pour le lecteur, ex :  #EXTVLCOPT:http-referrer=https://site.com/
            cle, _, valeur = ligne[len("#EXTVLCOPT:"):].partition("=")
            if cle == "http-user-agent":
                infos["ua"] = valeur.strip()
            elif cle == "http-referrer":
                infos["referer"] = valeur.strip()

        elif ligne and not ligne.startswith("#") and infos:
            # Première ligne non commentée après #EXTINF = le lien du flux
            infos["url"] = ligne
            # On écarte les chaînes pour adultes
            if "xxx" not in infos["categorie"].lower():
                chaines.append(infos)
            infos = None

    return chaines


def telecharger_playlist(code):
    """Télécharge la playlist ; si GitHub ne répond pas, reprend la copie locale."""
    copie = DOSSIER_CACHE / f"{code}.m3u"
    for essai in range(3):  # 3 essais : une coupure passagère ne doit pas faire échouer la liste
        try:
            reponse = requests.get(PLAYLISTS[code], timeout=30)
            reponse.raise_for_status()
            reponse.encoding = "utf-8"
            copie.write_text(reponse.text, encoding="utf-8")
            return reponse.text
        except requests.RequestException:
            if essai < 2:
                time.sleep(3 * (essai + 1))
    if copie.exists():
        return copie.read_text(encoding="utf-8")
    raise RuntimeError("liste introuvable sur GitHub (réessai automatique plus tard)")


# ---------- 2. Tester un flux ----------
def cors_ok(reponse):
    """Vrai si le serveur autorise notre page à lire ce fichier (règle CORS du navigateur)."""
    return reponse.headers.get("Access-Control-Allow-Origin") in ("*", ORIGINE)


def entetes_pour(ua="", referer=""):
    """En-têtes à envoyer pour une chaîne (certaines exigent leur propre User-Agent / Referer)."""
    entetes = dict(ENTETES)
    if ua:
        entetes["User-Agent"] = ua
    if referer:
        entetes["Referer"] = referer
    return entetes


def lire_playlist_hls(url, entetes):
    """Télécharge un fichier .m3u8.

    Renvoie (lignes, adresse finale après redirection, CORS autorisé ?)
    ou None si ce n'est pas une playlist HLS valide.
    """
    reponse = aller_chercher(url, headers=entetes, timeout=DELAI, stream=True)
    try:
        if reponse.status_code != 200:
            return None
        debut = controle.lire_limite(reponse, 400_000, 8).decode("utf-8", "ignore")
        if not debut.lstrip().startswith("#EXTM3U"):
            return None  # ce n'est pas un flux HLS : le lecteur ne saura pas le lire
        lignes = [ligne.strip() for ligne in debut.splitlines() if ligne.strip()]
        return lignes, reponse.url, cors_ok(reponse)
    finally:
        reponse.close()


def examiner(chaine):
    """Teste si un navigateur pourra vraiment lire la chaîne, jusqu'à un morceau de vidéo.

    Renvoie None si elle ne passe pas, sinon :
      "mode"    "direct" (le navigateur lit le flux seul) ou "relais" (via notre serveur)
      "vitesse" secondes de vidéo reçues par seconde (moins de 1 : ça coupe), None si inconnue
      "suite"   de quoi vérifier plus tard que le direct avance (voir `avance`)

    Un flux HLS a souvent 2 niveaux :
      playlist principale -> playlist d'une qualité -> morceaux de vidéo (segments)
    """
    url = chaine["url"]
    entetes = entetes_pour(chaine.get("ua"), chaine.get("referer"))
    # Le navigateur ne peut pas changer User-Agent / Referer : ces chaînes passent par le relais
    direct = not chaine.get("ua") and not chaine.get("referer")
    try:
        for _ in range(3):  # on descend de niveau en niveau
            demande = url
            resultat = lire_playlist_hls(url, entetes)
            if resultat is None:
                return None
            lignes, url, autorise = resultat
            texte = "\n".join(lignes)
            if not controle.playlist_lisible(texte):
                return None
            # Pas d'autorisation CORS ou lien en http : le navigateur sera bloqué
            if not autorise or not url.startswith("https://"):
                direct = False
            liens = [urljoin(url, l) for l in lignes if not l.startswith("#")]
            if not liens:
                return None
            durees = re.findall(r"#EXTINF:\s*([\d.]+)", texte)
            if durees:
                # Dernier niveau : on télécharge le début du dernier morceau de vidéo
                duree = float(durees[-1])
                segment = aller_chercher(liens[-1], headers=entetes, timeout=DELAI, stream=True)
                try:
                    if segment.status_code not in (200, 206):
                        return None
                    donnees = controle.lire_limite(segment, 128 * 1024, 6)
                    # Le débit est mesuré sur la suite : un téléchargement démarre toujours lentement
                    depart = time.monotonic()
                    suite = controle.lire_limite(segment, 256 * 1024, 6)
                    temps = max(time.monotonic() - depart, 0.001)
                    if not controle.segment_lisible(donnees, "METHOD=AES-128" in texte):
                        return None
                    if not cors_ok(segment) or not segment.url.startswith("https://"):
                        direct = False
                    taille = segment.headers.get("Content-Length", "")
                    vitesse = None
                    if taille.isdigit() and len(suite) >= 64 * 1024 and "#EXT-X-BYTERANGE" not in texte:
                        vitesse = round(duree * min(1, len(suite) / int(taille)) / temps, 2)
                finally:
                    segment.close()
                return {"mode": "direct" if direct else "relais", "vitesse": vitesse,
                        "suite": (demande, lignes, duree, time.monotonic())}
            url = liens[0]  # playlist principale : on suit la première qualité
        return None
    except Exception:
        # N'importe quelle erreur = la chaîne ne passe pas. Surtout ne rien laisser
        # remonter : une seule chaîne ferait échouer la liste entière.
        return None


def avance(chaine, examen):
    """Vrai si le direct progresse : une image figée répond bien, mais ne montre rien."""
    url, lignes, duree, lu_a = examen["suite"]
    time.sleep(max(0, lu_a + min(max(3 * duree, 15), 30) - time.monotonic()))
    entetes = entetes_pour(chaine.get("ua"), chaine.get("referer"))
    for essai in range(2):
        try:
            resultat = lire_playlist_hls(url, entetes)
            if resultat:
                return resultat[0] != lignes
        except Exception:
            pass
        time.sleep(2)
    return False


def flux_fonctionne(chaine):
    """Mode de lecture (« direct » / « relais »), ou None si la chaîne ne passe pas."""
    examen = examiner(chaine)
    return examen and examen["mode"]


def est_stable(chaine, vitesse):
    """Une chaîne sur laquelle on peut compter : débit confortable, et pas d'horaires ou de pays limités."""
    nom = chaine["nom"].lower()
    return (vitesse is None or vitesse >= VITESSE_CONFORT) \
        and "[not 24/7]" not in nom and "[geo-blocked]" not in nom


def avis(url):
    """(visiteurs qui ont pu regarder, visiteurs qui n'ont pas pu)"""
    votes = list(AVIS.get(url, {}).values())
    return sum(votes), len(votes) - sum(votes)


def donner_avis(url, ip, ok):
    with VERROU:
        votes = AVIS.setdefault(url, {})
        if ip in votes or len(votes) < 500:
            votes[ip] = ok


def fiable(chaine):
    """Mise en avant (et seule à pouvoir être payante) : stable, et confirmée par les visiteurs."""
    ok, ko = avis(chaine["url"])
    if ko >= 2 and ko >= ok:
        return False
    return chaine.get("stable", False) or (ok >= 3 and ok >= 4 * ko)


def est_payante(chaine):
    return paiements.chaine_premium(chaine) and fiable(chaine)


# ---------- Relais : notre serveur va chercher le flux à la place du navigateur ----------
PAS_EXPIRATION = 6 * 3600


def expiration():
    """Date de fin des liens créés maintenant (dans 12 à 18 h).

    Arrondie : tous les liens d'une même période sont identiques, donc la liste
    préparée peut être resservie à tous les visiteurs.
    """
    return (int(time.time()) // PAS_EXPIRATION + 3) * PAS_EXPIRATION


def signer(url, ua, referer, fin, premium):
    texte = f"{url}\n{ua}\n{referer}\n{fin}\n{int(premium)}".encode()
    return hmac.new(CLE_RELAIS, texte, hashlib.sha256).hexdigest()[:24]


def lien_relais(url, ua="", referer="", premium=False):
    """Adresse (sur notre site) qui renvoie le contenu de `url`.

    Le lien expire ; s'il est « premium », le relais exige en plus un abonnement actif :
    le copier à quelqu'un d'autre ne sert à rien.
    """
    fin = expiration()
    parametres = {"u": url}
    if ua:
        parametres["ua"] = ua
    if referer:
        parametres["r"] = referer
    if premium:
        parametres["p"] = "1"
    parametres["e"] = fin
    parametres["s"] = signer(url, ua, referer, fin, premium)
    return "/relais?" + urlencode(parametres)


def reecrire_playlist(texte, base, ua, referer, premium=False):
    """Dans un .m3u8, remplace chaque lien par un lien qui passe par notre relais."""
    def via_relais(lien):
        return lien_relais(urljoin(base, lien), ua, referer, premium)

    lignes = []
    for ligne in texte.splitlines():
        propre = ligne.strip()
        if propre and not propre.startswith("#"):
            ligne = via_relais(propre)  # lien vers une qualité ou un morceau de vidéo
        elif 'URI="' in propre:
            # Clés de chiffrement, pistes audio, sous-titres :  URI="..."
            ligne = re.sub(r'URI="([^"]+)"', lambda m: f'URI="{via_relais(m.group(1))}"', ligne)
        lignes.append(ligne)
    return "\n".join(lignes) + "\n"


# ---------- Lecture des fichiers du cache, gardée en mémoire ----------
_MEMO_FICHIERS = {}


def lire_json(chemin):
    """Lit un fichier JSON, mais ne le relit sur le disque que s'il a changé."""
    try:
        modif = chemin.stat().st_mtime_ns
    except OSError:
        return None
    memo = _MEMO_FICHIERS.get(chemin)
    if memo and memo[0] == modif:
        return memo[1]
    try:
        donnees = json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    _MEMO_FICHIERS[chemin] = (modif, donnees)
    return donnees


def version_fichier(chemin):
    try:
        return chemin.stat().st_mtime_ns
    except OSError:
        return 0


# ---------- 3. Chaînes masquées (signalées par le navigateur) ----------
def lire_masquees():
    """Renvoie {url: date} en oubliant les signalements trop anciens."""
    masquees = lire_json(FICHIER_MASQUEES)
    if not isinstance(masquees, dict):
        return {}
    limite = time.time() - DUREE_MASQUAGE
    return {url: date for url, date in masquees.items() if date > limite}


def masquer(url):
    with VERROU:
        masquees = lire_masquees()
        masquees[url] = time.time()
        FICHIER_MASQUEES.write_text(json.dumps(masquees), encoding="utf-8")


def trouver_chaine(url):
    """Cherche une chaîne connue (déjà testée) à partir de son adresse."""
    with VERROU:
        for avancement in EN_COURS.values():
            for c in avancement.get("chaines", []):
                if c["url"] == url:
                    return c
    for fichier in DOSSIER_CACHE.glob("*.v3.json"):
        donnees = lire_json(fichier) or {}
        for c in donnees.get("chaines", []):
            if c["url"] == url:
                return c
    return None


def recontroler(chaine, ip):
    """Un visiteur n'a pas pu lire la chaîne : le serveur la reteste lui-même.

    - le serveur ne la lit pas non plus -> elle est morte : masquée pour tout le monde ;
    - le serveur la lit -> le problème vient peut-être du visiteur (réseau, pays…) :
      on ne la masque qu'après les signalements de plusieurs personnes.
    """
    url = chaine["url"]
    try:
        if flux_fonctionne(chaine) is None:
            masquer(url)
            return
        donner_avis(url, ip, False)
        ok, ko = avis(url)
        if ko >= SEUIL_SIGNALEMENTS and ko > ok:
            masquer(url)
            with VERROU:
                AVIS.pop(url, None)  # nouvelle chance après la période de masquage
    finally:
        with VERROU:
            EN_CONTROLE.discard(url)


# ---------- 4. Vérifier toutes les chaînes d'un pays ----------
def fichier_resultat(code):
    # « v3 » : les anciens résultats (contrôle moins strict) sont ignorés et retestés
    return DOSSIER_CACHE / f"{code}.v3.json"


def lire_resultat(code):
    return lire_json(fichier_resultat(code))


def verifier_pays(code):
    """Tâche de fond : télécharge, teste chaque chaîne, enregistre celles qui marchent."""
    try:
        chaines = parser_m3u(telecharger_playlist(code))
        # Une même adresse peut apparaître deux fois : on garde la première
        chaines = list({c["url"]: c for c in chaines}.values())
        with VERROU:
            EN_COURS[code]["total"] = len(chaines)

        def tester(chaine):
            examen = examiner(chaine)
            if examen:
                chaine["mode"] = examen["mode"]
                chaine["stable"] = est_stable(chaine, examen["vitesse"])
            with VERROU:
                EN_COURS[code]["fait"] += 1
                if examen:
                    # Visible tout de suite dans la page, sans attendre la fin des tests
                    EN_COURS[code]["chaines"].append(dict(chaine))
            return examen

        with ThreadPoolExecutor(NB_TESTS_EN_PARALLELE) as groupe:
            resultats = list(groupe.map(tester, chaines))
            # 2e passage, un peu plus tard : on écarte les directs figés
            passees = [(c, e) for c, e in zip(chaines, resultats) if e]
            progres = list(groupe.map(lambda couple: avance(*couple), passees))
        valides = [c for (c, _), ok in zip(passees, progres) if ok]
        fichier_resultat(code).write_text(json.dumps({
            "date": time.time(),
            "total": len(chaines),
            "chaines": valides,
        }, ensure_ascii=False), encoding="utf-8")
    except Exception as erreur:  # on note l'erreur pour l'afficher dans la page
        print(f"[verification] {code} : échec — {type(erreur).__name__}: {erreur}", flush=True)
        ECHECS[code] = time.time()
        EN_COURS[code]["erreur"] = str(erreur)
        time.sleep(5)
    finally:
        with VERROU:
            if "erreur" not in EN_COURS[code]:
                del EN_COURS[code]


# ---------- 5. Les routes web ----------
def nouvel_avancement():
    return {"fait": 0, "total": 0, "chaines": []}


def lancer_verification(code):
    """Lance la vérification en arrière-plan (à appeler avec VERROU pris)."""
    EN_COURS[code] = nouvel_avancement()
    threading.Thread(target=verifier_pays, args=(code,), daemon=True).start()
    return EN_COURS[code]


def forcage_permis(code, resultat):
    """Un visiteur peut-il faire retester cette liste maintenant ? (à appeler avec VERROU pris)"""
    dernier = max(DERNIERS_FORCAGES.get(code, 0), resultat["date"] if resultat else 0)
    en_test = sum("erreur" not in a for a in EN_COURS.values())
    return time.time() - dernier >= DELAI_ENTRE_FORCAGES and en_test < MAX_VERIFICATIONS


def entretien():
    """Tâche de fond permanente : garde TOUTES les listes prêtes à l'avance.

    - au démarrage : prépare tous les pays (dans l'ordre du menu), puis les thèmes,
      puis les langues (les plus grosses listes, en dernier) ;
    - ensuite : reteste chaque liste un peu avant qu'elle ait 6 heures.
    Résultat : quand un visiteur change de pays, la liste est déjà prête.
    Les listes sont préparées l'une après l'autre, pour ne pas surcharger le serveur.
    """
    ordre = list(PAYS) + list(THEMES) + list(LANGUES)
    while True:
        for code in ordre:
            try:
                resultat = lire_resultat(code)
                if resultat and time.time() - resultat["date"] < DUREE_VERIFICATION - MARGE_RENOUVELLEMENT:
                    continue  # encore fraîche
                with VERROU:
                    avancement = EN_COURS.get(code)
                    if avancement and "erreur" not in avancement:
                        continue  # déjà en cours (lancée par un visiteur)
                    EN_COURS[code] = nouvel_avancement()
                verifier_pays(code)
                with VERROU:
                    # Échec (GitHub injoignable…) : on réessaiera au prochain tour
                    if "erreur" in EN_COURS.get(code, {}):
                        del EN_COURS[code]
            except Exception:  # la tâche d'entretien ne doit jamais s'arrêter
                time.sleep(30)
        time.sleep(PAUSE_ENTRETIEN)


def preparer(chaines, masquees, abonne=True):
    """Retire les chaînes masquées et ajoute le « lien » que le lecteur doit ouvrir.

    Chaînes TV'ON+ pour un visiteur non abonné : on montre la chaîne (nom, logo,
    catégorie) mais on n'envoie AUCUNE adresse de flux. Le verrou est donc vérifié
    par le serveur, pas seulement affiché par la page.
    """
    prets = []
    for c in chaines:
        if c["url"] in masquees:
            continue
        premium = est_payante(c)
        sure = fiable(c)
        if premium and not abonne:
            prets.append({
                "nom": c["nom"], "logo": c.get("logo", ""), "categorie": c.get("categorie", ""),
                # identifiant stable mais qui ne révèle pas l'adresse du flux
                "url": "premium:" + hashlib.sha256(c["url"].encode()).hexdigest()[:16],
                "premium": True, "verrou": True, "fiable": True,
            })
            continue
        c = dict(c)
        c["premium"], c["fiable"] = premium, sure
        c.pop("stable", None)
        # « lien » = l'adresse directe, ou celle de notre relais
        if c.get("mode") == "direct":
            c["lien"] = c["url"]
        else:
            c["lien"] = lien_relais(c["url"], c.get("ua", ""), c.get("referer", ""), premium)
        prets.append(c)
    return prets


@app.route("/api/lien", methods=["POST"])
def api_lien():
    """Redonne un lien valide pour une chaîne gardée sur le téléphone (favoris, récents)."""
    donnees = request.get_json(silent=True)
    url = donnees.get("url") if isinstance(donnees, dict) else None
    chaine = trouver_chaine(url) if isinstance(url, str) else None
    if chaine is None:
        return jsonify({"erreur": "chaîne inconnue"}), 404
    pret = preparer([chaine], {}, paiements.est_premium())[0]
    if pret.get("verrou"):
        return jsonify({"erreur": "Réservé à TV'ON+"}), 403
    return jsonify({"lien": pret["lien"]})


@app.route("/")
def accueil():
    # Listes de paires (et non dictionnaires) : Flask trierait les clés et l'ordre du menu serait perdu
    catalogue = {"pays": list(PAYS.items()), "themes": list(THEMES.items()),
                 "langues": list(LANGUES.items())}
    return render_template("index.html", catalogue=catalogue, version=VERSION_FICHIERS)


@app.route("/manifest.json")
def manifeste():
    """Permet d'installer le site comme une application sur le téléphone."""
    return jsonify({
        "name": "TV'ON",
        "short_name": "TV'ON",
        "description": "La télévision en direct, gratuite, sur ton téléphone.",
        "start_url": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#0b0b0f",
        "theme_color": "#0b0b0f",
        "lang": "fr",
        "icons": [{"src": "/static/icone.svg", "sizes": "any", "type": "image/svg+xml",
                   "purpose": "any maskable"}],
    })


@app.route("/api/chaines")
def api_chaines():
    """Liste des chaînes d'un pays / thème / langue.

    Pendant les tests, renvoie déjà les chaînes validées : `depuis` = nombre de
    chaînes que la page a déjà reçues (on n'envoie que les nouvelles).
    """
    code = request.args.get("pays", "fr").lower()
    if code not in PLAYLISTS:
        return jsonify({"erreur": "Choix inconnu"}), 400
    forcer = request.args.get("forcer") == "1"
    try:
        depuis = max(0, int(request.args.get("depuis", 0)))
    except ValueError:
        depuis = 0

    with VERROU:
        avancement = EN_COURS.get(code)
        resultat = lire_resultat(code)
        if avancement and "erreur" in avancement:
            del EN_COURS[code]
            avancement = None
        echec_recent = time.time() - ECHECS.get(code, 0) < PAUSE_APRES_ECHEC
        if echec_recent and not avancement and not resultat:
            # Le détail technique reste dans les journaux du serveur, jamais chez l'utilisateur
            return jsonify({"erreur": "Liste momentanément indisponible"}), 502

        a_jour = resultat and time.time() - resultat["date"] < DUREE_VERIFICATION

        if forcer and not avancement:
            forcer = forcage_permis(code, resultat)  # sinon : on renvoie la liste actuelle
            if forcer:
                DERNIERS_FORCAGES[code] = time.time()

        if not avancement and not echec_recent and (forcer or not a_jour):
            avancement = lancer_verification(code)

        if avancement and (forcer or not resultat):
            nouvelles = list(avancement["chaines"][depuis:])
            reponse = {"etat": "verification", "fait": avancement["fait"],
                       "total": avancement["total"]}
        else:
            nouvelles = None

    abonne = paiements.est_premium()
    if nouvelles is not None:
        reponse["chaines"] = preparer(nouvelles, lire_masquees(), abonne)
        reponse["recues"] = depuis + len(nouvelles)
        return jsonify(reponse)

    # Liste prête (si une revérification tourne, on montre l'ancienne en attendant).
    # Elle est préparée et compressée UNE fois, puis resservie à tous les visiteurs
    # tant que ni la liste ni les chaînes masquées n'ont changé.
    # Deux versions par liste : abonnés et non abonnés
    version = (resultat["date"], version_fichier(FICHIER_MASQUEES), expiration(),
               int(time.time()) // 120)  # les avis des visiteurs sont repris toutes les 2 min
    memo = LISTES_PRETES.get((code, abonne))
    if not memo or memo[0] != version:
        corps = json.dumps({
            "etat": "pret",
            "chaines": preparer(resultat["chaines"], lire_masquees(), abonne),
            "total": resultat["total"],
            "date": resultat["date"],
        }, ensure_ascii=False).encode("utf-8")
        memo = LISTES_PRETES[(code, abonne)] = (version, corps, gzip.compress(corps, 6))
    return reponse_compressee(memo[1], memo[2], "application/json")


@app.route("/api/compteurs")
def api_compteurs():
    """{code: nombre de chaînes stables} pour chaque liste déjà prête (affiché dans le menu)."""
    tranche = int(time.time()) // 120
    if _MEMO_COMPTEURS.get("tranche") != tranche:
        masquees = lire_masquees()
        compteurs = {}
        for code in PLAYLISTS:
            resultat = lire_resultat(code)
            if resultat:
                compteurs[code] = sum(c["url"] not in masquees and fiable(c) for c in resultat["chaines"])
        _MEMO_COMPTEURS.update(tranche=tranche, compteurs=compteurs)
    return jsonify(_MEMO_COMPTEURS["compteurs"])


_MEMO_COMPTEURS = {}

# {(code, abonné ?): (version, json, json compressé)}
LISTES_PRETES = {}


def accepte_gzip():
    return "gzip" in request.headers.get("Accept-Encoding", "")


def reponse_compressee(corps, corps_gzip, type_mime):
    if accepte_gzip():
        reponse = Response(corps_gzip, mimetype=type_mime)
        reponse.headers["Content-Encoding"] = "gzip"
    else:
        reponse = Response(corps, mimetype=type_mime)
    reponse.headers["Vary"] = "Accept-Encoding"
    reponse.headers["Cache-Control"] = "no-cache"
    return reponse


class ErreurDistante(Exception):
    """Le serveur de la chaîne a répondu par une erreur (404, 500…)."""
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class TropGros(Exception):
    """Fichier trop gros pour être gardé en mémoire : on le transmet directement."""


def telecharger_pour_relais(url, ua, referer, premium=False):
    """Télécharge un fichier du flux en entier (pour le cache partagé).

    Renvoie ({"corps", "type"}, taille, durée de vie dans le cache).
    """
    entetes = entetes_pour(ua, referer)
    entetes.pop("Origin", None)
    distant = SESSION_RELAIS.get(url, headers=entetes, timeout=DELAI, stream=True)
    try:
        if distant.status_code >= 400:
            raise ErreurDistante(distant.status_code)
        taille_annoncee = distant.headers.get("Content-Length", "")
        if taille_annoncee.isdigit() and int(taille_annoncee) > MAX_MORCEAU:
            raise TropGros()
        morceaux, taille = [], 0
        for morceau in distant.iter_content(64 * 1024):
            morceaux.append(morceau)
            taille += len(morceau)
            if taille > MAX_MORCEAU:
                raise TropGros()
        corps = b"".join(morceaux)
        adresse_finale = distant.url
        type_mime = type_sans_danger(distant.headers.get("Content-Type", "video/mp2t"))
    finally:
        distant.close()

    if corps.lstrip().startswith(b"#EXTM3U"):
        # Playlist : on réécrit ses liens pour qu'ils passent aussi par le relais
        texte = reecrire_playlist(corps.decode("utf-8", "ignore"), adresse_finale, ua, referer, premium)
        corps = texte.encode("utf-8")
        return {"corps": corps, "type": "application/vnd.apple.mpegurl", "playlist": True}, \
            len(corps), DUREE_CACHE_PLAYLIST
    return {"corps": corps, "type": type_mime, "playlist": False}, len(corps), DUREE_CACHE_SEGMENT


def relais_direct(url, ua, referer):
    """Transmission au fil de l'eau, sans cache (demandes partielles « Range », gros fichiers)."""
    entetes = entetes_pour(ua, referer)
    entetes.pop("Origin", None)
    if "Range" in request.headers:
        entetes["Range"] = request.headers["Range"]
    try:
        distant = SESSION_RELAIS.get(url, headers=entetes, timeout=DELAI, stream=True)
    except requests.RequestException:
        abort(502)
    if distant.status_code >= 400:
        distant.close()
        abort(distant.status_code if distant.status_code < 600 else 502)

    def transmettre():
        try:
            yield from distant.iter_content(64 * 1024)
        except (requests.RequestException, OSError):
            pass
        finally:
            distant.close()

    entetes_reponse = {}
    if "Content-Range" in distant.headers:
        entetes_reponse["Content-Range"] = distant.headers["Content-Range"]
    if "Content-Length" in distant.headers and "Content-Encoding" not in distant.headers:
        entetes_reponse["Content-Length"] = distant.headers["Content-Length"]
    return Response(transmettre(), status=distant.status_code,
                    content_type=type_sans_danger(distant.headers.get("Content-Type", "video/mp2t")),
                    headers=entetes_reponse)


@app.route("/relais")
def relais():
    """Va chercher un fichier du flux (playlist ou morceau de vidéo) et le renvoie au navigateur.

    Grâce au cache partagé, un même fichier n'est téléchargé qu'une fois, quel que
    soit le nombre de visiteurs qui regardent la chaîne en même temps.
    """
    url = request.args.get("u", "")
    ua = request.args.get("ua", "")
    referer = request.args.get("r", "")
    if not url.startswith(("http://", "https://")):
        abort(400)
    fin = request.args.get("e", "")
    premium = request.args.get("p") == "1"
    attendu = signer(url, ua, referer, fin, premium)
    if not hmac.compare_digest(request.args.get("s", "").encode(), attendu.encode()):
        abort(403)  # lien non signé par nous : refusé
    if int(fin) < time.time():
        abort(403)  # lien expiré : la page en redemande un
    if premium and not paiements.acces_relais_premium():
        abort(403)  # réservé aux abonnés, même avec un lien valide

    if "Range" in request.headers:
        return relais_direct(url, ua, referer)

    try:
        fichier = CACHE_RELAIS.obtenir((url, ua, referer, premium),
                                       lambda: telecharger_pour_relais(url, ua, referer, premium))
    except TropGros:
        return relais_direct(url, ua, referer)
    except ErreurDistante as erreur:
        abort(erreur.code if erreur.code < 600 else 502)
    except (requests.RequestException, OSError, TimeoutError):
        abort(502)

    if fichier["playlist"]:
        return Response(fichier["corps"], mimetype=fichier["type"],
                        headers={"Cache-Control": "no-cache"})
    # Un morceau de vidéo ne change jamais : le navigateur (ou un CDN) peut le garder
    return Response(fichier["corps"], content_type=fichier["type"],
                    headers={"Cache-Control": f"{'private' if premium else 'public'}, max-age=300"})


@app.route("/api/signaler", methods=["POST"])
def api_signaler():
    """Le navigateur prévient qu'une chaîne n'a pas pu être lue : le serveur la reteste."""
    donnees = request.get_json(silent=True)
    url = donnees.get("url") if isinstance(donnees, dict) else None
    if not isinstance(url, str) or not url:
        return jsonify({"erreur": "url manquante"}), 400
    ip = request.remote_addr or ""
    if not LIMITE_SIGNALEMENTS.prendre(ip):
        return jsonify({"erreur": "Trop de signalements"}), 429
    # On n'accepte que des chaînes que l'on connaît (personne ne peut remplir le fichier)
    chaine = trouver_chaine(url)
    if chaine is None:
        return jsonify({"erreur": "chaîne inconnue"}), 404
    with VERROU:
        if url in EN_CONTROLE:
            return jsonify({"ok": True})
        EN_CONTROLE.add(url)
    threading.Thread(target=recontroler, args=(chaine, ip), daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/lecture", methods=["POST"])
def api_lecture():
    """Le navigateur confirme que la chaîne s'est bien lue : elle gagne en fiabilité."""
    donnees = request.get_json(silent=True)
    url = donnees.get("url") if isinstance(donnees, dict) else None
    ip = request.remote_addr or ""
    if not isinstance(url, str) or not LIMITE_LECTURES.prendre(ip) or trouver_chaine(url) is None:
        return jsonify({"ok": False})
    donner_avis(url, ip, True)
    return jsonify({"ok": True})


# ---------- Compression des pages, CSS et JS ----------
TYPES_COMPRESSIBLES = ("text/html", "text/css", "text/javascript", "application/javascript",
                       "application/json", "image/svg+xml")
_MEMO_COMPRESSION = {}  # fichiers statiques déjà compressés : {(chemin, etag): données}


@app.after_request
def compresser(reponse):
    if (reponse.status_code != 200 or not accepte_gzip()
            or "Content-Encoding" in reponse.headers
            or reponse.mimetype not in TYPES_COMPRESSIBLES):
        return reponse
    statique = reponse.direct_passthrough  # fichier du dossier static/
    cle = (request.path, reponse.headers.get("ETag")) if statique else None
    if cle and cle in _MEMO_COMPRESSION:
        donnees = _MEMO_COMPRESSION[cle]
    else:
        reponse.direct_passthrough = False
        brut = reponse.get_data()
        if len(brut) < 1024:
            return reponse
        donnees = gzip.compress(brut, 6)
        if cle:
            _MEMO_COMPRESSION[cle] = donnees
    reponse.direct_passthrough = False
    reponse.set_data(donnees)
    reponse.headers["Content-Encoding"] = "gzip"
    reponse.headers["Vary"] = "Accept-Encoding"
    return reponse


@app.route("/sante")
def sante():
    """Pour l'hébergeur : répond « ok » tant que le serveur tourne."""
    return "ok"


@app.route("/api/stats")
def stats():
    """Efficacité du cache partagé (combien de téléchargements ont été évités)."""
    return jsonify({"cache_relais": CACHE_RELAIS.etat(),
                    "verifications_en_cours": list(EN_COURS)})


# Toutes les listes sont préparées dès que le serveur démarre, puis renouvelées
threading.Thread(target=entretien, daemon=True).start()
# Comptes et paiement TV'ON+
paiements.demarrer()


if __name__ == "__main__":
    # threaded=True : la page reste réactive pendant les vérifications
    app.run(port=int(os.environ.get("PORT", 5000)), threaded=True)
