"""
Contrôle du contenu d'une chaîne
--------------------------------
Répondre « 200 OK » ne suffit pas : on vérifie que les navigateurs sauront lire la vidéo.
"""

import re
import time

H264 = 0x1B  # type de piste vidéo lu par tous les navigateurs


def lire_limite(reponse, maximum, delai):
    """Lit au plus `maximum` octets et `delai` secondes (un serveur au goutte-à-goutte ne bloque pas)."""
    debut, morceaux, taille = time.monotonic(), [], 0
    while taille < maximum:
        morceau = reponse.raw.read1(min(65536, maximum - taille), decode_content=True)
        if not morceau:
            break
        morceaux.append(morceau)
        taille += len(morceau)
        if time.monotonic() - debut > delai:
            break
    return b"".join(morceaux)


def pistes_ts(donnees):
    """Types des pistes d'un morceau MPEG-TS. None si ce n'est pas du MPEG-TS, vide si inconnus."""
    debut = next((i for i in range(min(len(donnees) - 376, 2000))
                  if donnees[i] == donnees[i + 188] == donnees[i + 376] == 0x47), None)
    if debut is None:
        return None
    pid_pmt = None
    for p in range(debut, len(donnees) - 187, 188):
        paquet = donnees[p:p + 188]
        if paquet[0] != 0x47 or not paquet[1] & 0x40:
            continue
        pid = (paquet[1] & 31) << 8 | paquet[2]
        o = 4 + (1 + paquet[4] if paquet[3] & 0x20 else 0)
        if o >= 187:
            continue
        table = paquet[o + 1 + paquet[o]:]
        if len(table) < 12:
            continue
        if pid == 0 and table[0] == 0:
            q = 8  # premier programme (le n° 0 désigne une autre table)
            while q + 4 <= len(table) and table[q] == table[q + 1] == 0:
                q += 4
            if q + 4 <= len(table):
                pid_pmt = (table[q + 2] & 31) << 8 | table[q + 3]
        elif pid == pid_pmt and table[0] == 2:
            fin = min(3 + ((table[1] & 15) << 8 | table[2]) - 4, len(table))
            q, types = 12 + ((table[10] & 15) << 8 | table[11]), set()
            while q + 5 <= fin:
                types.add(table[q])
                q += 5 + ((table[q + 3] & 15) << 8 | table[q + 4])
            return types
    return set()


def playlist_lisible(texte):
    """Faux si la playlist annonce un contenu protégé, terminé, ou un format illisible."""
    if "SAMPLE-AES" in texte or "#EXT-X-ENDLIST" in texte:
        return False
    codecs = re.findall(r'CODECS="([^"]+)"', texte)
    # Une seule qualité lisible suffit : le lecteur choisira celle-là
    return not codecs or any(re.search(r"avc[13]", c) for c in codecs)


def segment_lisible(donnees, chiffre):
    """Vrai si ce morceau contient de la vidéo que les navigateurs savent lire."""
    if len(donnees) < 2000:
        return False
    if chiffre:
        return True  # illisible pour nous, mais le lecteur a la clé
    types = pistes_ts(donnees)
    if types is not None:
        return not types or H264 in types  # ni son seul, ni MPEG-2 / HEVC (illisibles partout ou presque)
    return donnees[4:8] in (b"ftyp", b"styp", b"moof", b"sidx", b"moov", b"emsg", b"prft")
