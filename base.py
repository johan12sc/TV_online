"""
Base de données : comptes et paiements
--------------------------------------
- En production (Heroku) : PostgreSQL, adresse fournie par la variable DATABASE_URL.
- En local (sans DATABASE_URL) : un simple fichier SQLite (cache/tvon.db).
  ATTENTION : sur un hébergeur dont le disque est effacé (Render gratuit), SQLite
  perdrait les abonnements. Le paiement doit tourner avec PostgreSQL.

Les requêtes s'écrivent avec des « ? » ; ils sont convertis pour PostgreSQL.
"""

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

ADRESSE = os.environ.get("DATABASE_URL", "")
POSTGRES = ADRESSE.startswith(("postgres://", "postgresql://"))

TABLES_POSTGRES = [
    """CREATE TABLE IF NOT EXISTS utilisateurs (
        id SERIAL PRIMARY KEY,
        telephone TEXT UNIQUE NOT NULL,
        pin_hash TEXT NOT NULL,
        premium_jusqu_a DOUBLE PRECISION NOT NULL DEFAULT 0,
        cree_le DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS paiements (
        id SERIAL PRIMARY KEY,
        reference TEXT UNIQUE NOT NULL,
        jeko_id TEXT,
        utilisateur_id INTEGER NOT NULL REFERENCES utilisateurs(id),
        offre TEXT NOT NULL,
        montant INTEGER NOT NULL,
        methode TEXT NOT NULL,
        statut TEXT NOT NULL,
        cree_le DOUBLE PRECISION NOT NULL,
        verifie_le DOUBLE PRECISION NOT NULL DEFAULT 0,
        paye_le DOUBLE PRECISION
    )""",
    "CREATE INDEX IF NOT EXISTS paiements_statut ON paiements (statut, cree_le)",
]

TABLES_SQLITE = [t.replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
                 .replace("DOUBLE PRECISION", "REAL") for t in TABLES_POSTGRES]

if POSTGRES:
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    # Quelques connexions gardées ouvertes et partagées (la base « Mini » en accepte 20)
    _pool = ConnectionPool(ADRESSE, min_size=1, max_size=8, kwargs={"row_factory": dict_row},
                           open=True)
else:
    _FICHIER = Path(__file__).parent / "cache" / "tvon.db"
    _FICHIER.parent.mkdir(exist_ok=True)
    _verrou_sqlite = threading.Lock()


def _sql(requete):
    return requete.replace("?", "%s") if POSTGRES else requete


def executer(requete, parametres=(), *, un=False, tous=False):
    """Exécute une requête. un=True -> une ligne (dict) ou None ; tous=True -> liste de dicts."""
    if POSTGRES:
        with _pool.connection() as connexion:
            curseur = connexion.execute(_sql(requete), parametres)
            if un:
                return curseur.fetchone()
            if tous:
                return curseur.fetchall()
            return curseur.rowcount
    with _verrou_sqlite:
        connexion = sqlite3.connect(_FICHIER)
        connexion.row_factory = sqlite3.Row
        try:
            curseur = connexion.execute(requete, parametres)
            if un:
                ligne = curseur.fetchone()
                resultat = dict(ligne) if ligne else None
            elif tous:
                resultat = [dict(l) for l in curseur.fetchall()]
            else:
                resultat = curseur.rowcount
            connexion.commit()  # aussi pour INSERT … RETURNING
            return resultat
        finally:
            connexion.close()


@contextmanager
def transaction():
    """Plusieurs requêtes « tout ou rien » : à la moindre erreur, aucune n'est enregistrée.

        with base.transaction() as sql:
            sql("UPDATE …", (…))      # renvoie le curseur
            sql("UPDATE …", (…))
    """
    if POSTGRES:
        # Le pool valide à la fin du bloc, ou annule tout en cas d'erreur
        with _pool.connection() as connexion:
            yield lambda requete, parametres=(): connexion.execute(_sql(requete), parametres)
        return
    with _verrou_sqlite:
        connexion = sqlite3.connect(_FICHIER)
        try:
            with connexion:  # valide à la fin du bloc, ou annule tout en cas d'erreur
                yield connexion.execute
        finally:
            connexion.close()


def preparer_tables():
    for table in (TABLES_POSTGRES if POSTGRES else TABLES_SQLITE):
        executer(table)
