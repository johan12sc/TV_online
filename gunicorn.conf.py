"""
Réglages du serveur web (gunicorn) pour supporter beaucoup de visiteurs.

Lancer :  gunicorn -c gunicorn.conf.py app:app

Tout se règle aussi par variables d'environnement, sans toucher au code :
  PORT            port d'écoute (fourni automatiquement par la plupart des hébergeurs)
  THREADS         nombre de demandes traitées en même temps (défaut 128)
  CACHE_RELAIS_MO mémoire du cache vidéo partagé, en Mo (défaut 200, lu par app.py)
"""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '5000')}"

# UN seul processus : l'avancement des tests et le cache vidéo partagé sont en mémoire,
# ils doivent être communs à tous les visiteurs.
workers = 1

# Beaucoup de fils : chaque visiteur qui télécharge un morceau de vidéo en occupe un
# pendant quelques secondes (plus longtemps sur un téléphone en 3G/4G lente).
worker_class = "gthread"
threads = int(os.environ.get("THREADS", 128))

# Un morceau de vidéo vers un téléphone lent peut prendre du temps
timeout = 120
graceful_timeout = 30
# Garde la connexion ouverte entre deux morceaux de vidéo (le lecteur en demande toutes les 2 à 6 s)
keepalive = 10

# Journaux lisibles chez l'hébergeur
accesslog = None          # pas de ligne par requête vidéo (il y en aurait des milliers)
errorlog = "-"
loglevel = "info"
