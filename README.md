# TV'ON

Interface de télévision en direct (IPTV) à partir des playlists publiques de
[iptv-org/iptv](https://github.com/iptv-org/iptv), faite en Python avec Flask.

- Télécharge la playlist d'un pays et teste chaque chaîne
- N'affiche que les chaînes qui fonctionnent, retire celles qui échouent
- Se met à jour toutes les 6 heures
- **Relais** : les chaînes que le navigateur ne peut pas lire seul (pas de CORS,
  lien en `http://`, Referer/User-Agent exigé) passent par le serveur
  (`/relais`). C'est ce qui permet d'afficher beaucoup plus de chaînes.
- Menu : pays, thèmes (films, sport, infos…) et langues (toutes les chaînes en français…)
- Design « plateforme de streaming » pensé pour le mobile : bannière à la une,
  rangées par catégorie, navigation en bas, panneau de choix du pays
- Les chaînes apparaissent **pendant** le test, et chaque liste est gardée sur le
  téléphone : changer de pays est instantané après la première visite
- Chaîne en panne : retirée tout de suite, retestée par le serveur, et passage
  automatique à la suivante
- Ma liste (favoris), récemment regardées, précédente / suivante, image dans
  l'image, partage, raccourcis clavier (N, P, F, M, L, /), installable comme une appli

## Lancer en local

    python -m venv venv
    venv\Scripts\activate        (Windows)   ou   source venv/bin/activate
    pip install -r requirements.txt
    python app.py

Puis ouvrir http://localhost:5000

## En production

    gunicorn -c gunicorn.conf.py app:app

- `gunicorn.conf.py` : 1 processus, 128 fils (variable `THREADS`)
- **Cache vidéo partagé** (`cache_partage.py`) : quand plusieurs personnes
  regardent la même chaîne, chaque morceau de vidéo n'est téléchargé qu'une
  fois. Taille réglable avec la variable `CACHE_RELAIS_MO` (défaut 200 Mo).
- `/sante` : vérification pour l'hébergeur · `/api/stats` : efficacité du cache
- Liste des chaînes, pages, CSS et JS envoyés compressés (gzip)

- **Listes toujours prêtes** : au démarrage, le serveur prépare tous les pays,
  thèmes et langues, puis reteste chacun avant ses 6 heures. Changer de pays
  ne fait jamais attendre.

### Variables d'environnement

| Variable | Rôle |
|---|---|
| `CLE_RELAIS` | Clé secrète qui signe les liens du relais (obligatoire, fixe) |
| `SITE_URL` | Adresse publique du site, ex. `https://tv-on.herokuapp.com` |
| `CACHE_RELAIS_MO` | Mémoire du cache vidéo partagé (défaut 200) |
| `THREADS` | Demandes traitées en même temps (défaut 128) |

Fichiers fournis : `Procfile` + `.python-version` (Heroku), `render.yaml` (Render).
