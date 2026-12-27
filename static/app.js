"use strict";
/* =========================================================
   TV'ON — interface
   ---------------------------------------------------------
   1. Données et petits outils
   2. Mémoire du téléphone (favoris, récents, listes en cache)
   3. Chargement des chaînes (progressif : elles apparaissent pendant le test)
   4. Affichage : bannière, catégories, rangées, grille
   5. Lecteur : connexion, reconnexion, chaînes en panne
   6. Panneau des pays, recherche, navigation, raccourcis
   ========================================================= */

// ---------- 1. Données et petits outils ----------
const CATALOGUE = window.CATALOGUE;
const NOMS = new Map([...CATALOGUE.pays, ...CATALOGUE.themes, ...CATALOGUE.langues]);
const TYPE = new Map([
  ...CATALOGUE.pays.map(([c]) => [c, "pays"]),
  ...CATALOGUE.themes.map(([c]) => [c, "theme"]),
  ...CATALOGUE.langues.map(([c]) => [c, "langue"]),
]);
const ICONES_THEMES = {
  animation: "🎨", kids: "🧸", movies: "🎬", series: "📺", sports: "⚽",
  news: "📰", music: "🎵", documentary: "🌍", entertainment: "🎉", comedy: "😂",
};

// Catégories d'iptv-org traduites en français
const TRADUCTIONS = {
  general: "Généraliste", news: "Infos", entertainment: "Divertissement", movies: "Films",
  series: "Séries", sports: "Sport", music: "Musique", kids: "Enfants", animation: "Animation",
  documentary: "Documentaires", comedy: "Comédie", culture: "Culture", religious: "Religion",
  lifestyle: "Art de vivre", business: "Économie", education: "Éducation", cooking: "Cuisine",
  travel: "Voyage", outdoor: "Nature", science: "Sciences", family: "Famille", classic: "Classiques",
  legislative: "Politique", auto: "Auto", shop: "Shopping", weather: "Météo", relax: "Détente",
  public: "Service public", undefined: "Autres", autres: "Autres", "animé": "Animé",
};
// Ordre des rangées sur la page d'accueil
const ORDRE_CATEGORIES = ["Animé", "Généraliste", "Infos", "Divertissement", "Films", "Séries",
  "Sport", "Enfants", "Animation", "Musique", "Documentaires", "Comédie"];

const ASTUCES = [
  "On teste chaque chaîne une par une pour t'éviter les écrans noirs.",
  "Les chaînes qui marchent apparaissent déjà juste en dessous 👇",
  "Tu peux commencer à regarder sans attendre la fin du test.",
  "La prochaine fois, cette liste s'ouvrira instantanément ⚡",
  "Ajoute tes chaînes préférées à « Ma liste » avec le ♥.",
  "Astuce : installe le site sur ton écran d'accueil, comme une vraie appli.",
];

const PAR_PAGE = 60;          // cartes ajoutées à chaque fois dans la grille
const PAR_RANGEE = 24;        // cartes maximum par rangée
const MAX_REPRISES = 5;       // reconnexions automatiques si le direct se coupe
const MAX_SAUTS_AUTO = 3;     // chaînes en panne sautées automatiquement d'affilée
const DELAI_ABANDON = 25000;  // ms : au-delà, une chaîne qui n'affiche rien est considérée en panne
const DUREE_PANNE = 3 * 24 * 3600 * 1000;

const $ = id => document.getElementById(id);
const attendre = ms => new Promise(r => setTimeout(r, ms));
const echapper = t => String(t ?? "").replace(/[&<>"']/g, c =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const normaliser = t => t.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

function drapeau(code) {
  if (TYPE.get(code) === "theme") return ICONES_THEMES[code] || "📺";
  if (TYPE.get(code) === "langue") return "🗣️";
  const iso = code === "uk" ? "GB" : code.toUpperCase();
  return String.fromCodePoint(...[...iso].map(l => 127397 + l.charCodeAt(0)));
}

function teinte(texte) {
  let h = 0;
  for (const l of texte) h = (h * 31 + l.charCodeAt(0)) % 360;
  return h;
}

function initiales(nom) {
  const mots = nom.replace(/[^\p{L}\p{N} ]/gu, " ").split(" ").filter(Boolean);
  if (!mots.length) return "TV";
  if (mots.length === 1) return mots[0].slice(0, 3).toUpperCase();
  return (mots[0][0] + mots[1][0]).toUpperCase();
}

function traduire(categorie) {
  const cle = categorie.trim().toLowerCase();
  return TRADUCTIONS[cle] || categorie.trim();
}

/** Ajoute à une chaîne ce qu'il faut pour l'afficher joliment. */
function enrichir(c) {
  let titre = c.nom;
  let qualite = "";
  const q = titre.match(/\((\d{3,4})[pi]\)/i);
  if (q) {
    const h = Number(q[1]);
    qualite = h >= 2160 ? "4K" : h >= 1080 ? "FHD" : h >= 720 ? "HD" : "SD";
  }
  const pas24 = /\[not 24\/7\]/i.test(titre);
  titre = titre.replace(/\(\d{3,4}[pi]\)/gi, "").replace(/\[[^\]]*\]/g, "")
    .replace(/\s{2,}/g, " ").trim() || c.nom;
  const cats = [...new Set((c.categorie || "Autres").split(";").map(traduire).filter(Boolean))];
  return { ...c, titre, qualite, pas24, cats, teinte: teinte(titre), fiable: c.fiable !== false };
}

// Version courte d'une chaîne, pour la garder dans la mémoire du téléphone
const resume = c => ({ url: c.url, lien: c.lien, nom: c.nom, logo: c.logo, categorie: c.categorie, mode: c.mode, fiable: c.fiable });

// ---------- 2. Mémoire du téléphone ----------
const stock = {
  lire(cle, defaut) {
    try { const v = localStorage.getItem("tv." + cle); return v ? JSON.parse(v) : defaut; }
    catch { return defaut; }
  },
  ecrire(cle, valeur) {
    try { localStorage.setItem("tv." + cle, JSON.stringify(valeur)); return true; }
    catch { return false; }
  },
};

let favoris = stock.lire("favoris", []);
let recents = stock.lire("recents", []);
let pannes = stock.lire("pannes", {});
// On oublie les pannes trop anciennes : la chaîne a peut-être été réparée
for (const [url, date] of Object.entries(pannes)) if (Date.now() - date > DUREE_PANNE) delete pannes[url];
stock.ecrire("pannes", pannes);

const estFavori = url => favoris.some(f => f.url === url);

function basculerFavori(c) {
  if (estFavori(c.url)) {
    favoris = favoris.filter(f => f.url !== c.url);
    toast(`Retirée de Ma liste`);
  } else {
    favoris.unshift(resume(c));
    favoris = favoris.slice(0, 200);
    toast(`♥ ${c.titre} ajoutée à Ma liste`);
  }
  stock.ecrire("favoris", favoris);
  majBoutonFavori();
  rendre({ doux: true });
}

function ajouterRecent(c) {
  recents = [resume(c), ...recents.filter(r => r.url !== c.url)].slice(0, 15);
  stock.ecrire("recents", recents);
}

function lireCacheListe(code) {
  const cache = stock.lire("liste." + code, null);
  return cache && Array.isArray(cache.chaines) ? cache : null;
}

function ecrireCacheListe(code, donnees) {
  const ok = stock.ecrire("liste." + code, {
    date: donnees.date, total: donnees.total, chaines: donnees.chaines.map(resume),
  });
  if (!ok) {
    // Mémoire pleine : on libère les autres listes et on réessaie
    Object.keys(localStorage).filter(k => k.startsWith("tv.liste.")).forEach(k => localStorage.removeItem(k));
    stock.ecrire("liste." + code, { date: donnees.date, total: donnees.total, chaines: donnees.chaines.map(resume) });
  }
}

// ---------- État de l'application ----------
const etat = {
  code: null,          // pays / thème / langue choisi
  chaines: [],         // chaînes disponibles (enrichies)
  total: 0,            // nombre de chaînes dans la liste d'origine
  date: 0,             // date de la dernière vérification par le serveur
  enTest: false,       // le serveur est en train de tester
  depuisCache: false,  // on affiche une liste gardée sur le téléphone
  progres: { fait: 0, total: 0, debut: 0 },
  erreur: null,
  vue: "accueil",      // accueil | categorie | recherche | maliste
  categorie: null,
  recherche: "",
  grille: [], grilleAffichees: 0,
  sequence: [],        // liste parcourue avec « précédent / suivant »
  active: null,        // chaîne en cours de lecture
  hls: null,
  aDemarre: false, reprises: 0, essaiMedia: false, sautsAuto: 0,
  minuteurs: [],
  chargement: 0,
};

// ---------- Éléments de la page ----------
const video = $("video");
const corps = document.body;

// ---------- 3. Chargement des chaînes ----------
function appliquerListe(chaines, total, date) {
  etat.chaines = chaines
    .filter(c => !pannes[c.url])
    .map(enrichir)
    // Les chaînes stables d'abord, partout (rangées, recherche, chaîne suivante…)
    .sort((a, b) => b.fiable - a.fiable || a.titre.localeCompare(b.titre, "fr", { sensitivity: "base" }));
  etat.total = total;
  etat.date = date;
}

// Message affiché à l'utilisateur : jamais de détail technique
const MESSAGE_INDISPONIBLE = "Le service est très demandé en ce moment. Patiente quelques secondes puis réessaie.";

/** Erreur montrée telle quelle à l'utilisateur (les autres sont remplacées par un message simple). */
class ErreurAffichable extends Error {}

/** Lit une réponse JSON ; si le serveur a renvoyé autre chose, message simple. */
async function lireReponse(reponse, defaut) {
  let donnees = null;
  try { donnees = await reponse.json(); } catch { /* page d'erreur au lieu des données */ }
  if (!donnees) throw new ErreurAffichable(MESSAGE_INDISPONIBLE);
  if (!reponse.ok) throw new ErreurAffichable(donnees.erreur || defaut);
  return donnees;
}

function messagePour(e) {
  return e instanceof ErreurAffichable ? e.message : "Connexion au service impossible. Vérifie ta connexion internet puis réessaie.";
}

/** Demande une page de la liste. Renvoie null si le serveur a eu un raté passager. */
async function demanderListe(adresse) {
  let reponse, donnees;
  try {
    reponse = await fetch(adresse, { cache: "no-store" });
    donnees = await reponse.json();
  } catch {
    return null;  // réseau coupé, serveur qui redémarre, page d'erreur au lieu des données…
  }
  if (!reponse.ok || !donnees || !Array.isArray(donnees.chaines)) return null;
  return donnees;
}

async function chargerPays(code, forcer = false) {
  const numero = ++etat.chargement;
  etat.code = code;
  etat.erreur = null;
  stock.ecrire("pays", code);
  majBoutonPays();
  if (etat.vue === "categorie") etat.vue = "accueil";
  etat.categorie = null;

  // 1) Liste gardée sur le téléphone : affichée tout de suite
  const cache = forcer ? null : lireCacheListe(code);
  etat.depuisCache = Boolean(cache);
  if (cache) appliquerListe(cache.chaines, cache.total, cache.date);
  else appliquerListe([], 0, 0);
  etat.enTest = false;
  etat.progres = { fait: 0, total: 0, debut: 0 };
  rendre();
  if (!etat.active) window.scrollTo({ top: 0 });

  // 2) On demande la liste à jour au serveur
  let recues = 0;
  const partielles = [];
  let dernierRendu = 0;
  let ratesDeSuite = 0;
  try {
    for (;;) {
      const adresse = `/api/chaines?pays=${encodeURIComponent(code)}&depuis=${recues}${forcer ? "&forcer=1" : ""}`;
      const donnees = await demanderListe(adresse);
      if (numero !== etat.chargement) return;  // l'utilisateur a changé de pays entre-temps
      if (!donnees) {
        // Raté passager : on réessaie en silence (l'écran d'attente reste affiché)
        if (++ratesDeSuite > 8) throw new Error(MESSAGE_INDISPONIBLE);
        await attendre(Math.min(1500 * ratesDeSuite, 6000));
        if (numero !== etat.chargement) return;
        continue;
      }
      ratesDeSuite = 0;

      if (donnees.etat === "pret") {
        etat.enTest = false;
        etat.depuisCache = false;
        appliquerListe(donnees.chaines, donnees.total, donnees.date);
        ecrireCacheListe(code, donnees);
        rendre({ doux: true });
        return;
      }

      // Tests en cours : on affiche déjà les chaînes validées
      forcer = false;
      recues = donnees.recues;
      partielles.push(...donnees.chaines);
      etat.enTest = true;
      if (donnees.total && !etat.progres.debut) etat.progres.debut = Date.now();
      etat.progres.fait = donnees.fait;
      etat.progres.total = donnees.total;

      const maintenant = Date.now();
      if (etat.depuisCache) {
        if (!dernierRendu) { rendre({ doux: true }); dernierRendu = maintenant; }  // affiche « mise à jour… »
      } else if ((donnees.chaines.length || !dernierRendu) && maintenant - dernierRendu > 2500) {
        appliquerListe(partielles, donnees.total, 0);
        rendre({ doux: true });
        dernierRendu = maintenant;
      } else {
        majPreparation();
      }
      await attendre(1200);
    }
  } catch (erreur) {
    if (numero !== etat.chargement) return;
    etat.enTest = false;
    if (partielles.length && !etat.depuisCache) appliquerListe(partielles, etat.progres.total, 0);
    if (!etat.chaines.length) etat.erreur = MESSAGE_INDISPONIBLE;
    else toast("Mise à jour impossible pour le moment");
    rendre({ doux: true });
  }
}

// ---------- 4. Affichage ----------
function categoriesDisponibles() {
  const compte = new Map();
  etat.chaines.forEach(c => c.cats.forEach(n => compte.set(n, (compte.get(n) || 0) + 1)));
  return [...compte.entries()].sort((a, b) => {
    const ia = ORDRE_CATEGORIES.indexOf(a[0]), ib = ORDRE_CATEGORIES.indexOf(b[0]);
    if (a[0] === "Autres") return 1;
    if (b[0] === "Autres") return -1;
    if (ia !== -1 || ib !== -1) return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    return b[1] - a[1];
  });
}

/** Redessine la page. doux = on garde la position de défilement des rangées. */
function rendre({ doux = false } = {}) {
  majNavigation();
  majAccroche();
  rendreFiltres();
  majPreparation();
  majPied();

  const enGrille = etat.vue !== "accueil";
  $("rangees").hidden = enGrille;
  $("vue-grille").hidden = !enGrille;
  $("vide").hidden = true;

  if (etat.erreur) {
    $("rangees").hidden = true;
    $("vue-grille").hidden = true;
    afficherVide("⚠️", "Impossible de charger les chaînes", etat.erreur,
      "Réessayer", () => chargerPays(etat.code));
    return;
  }
  if (enGrille) rendreGrille(doux);
  else rendreRangees(doux);
}

// Bannière d'accueil : une chaîne « à la une », différente chaque jour
function chaineVedette() {
  const ouvertes = etat.chaines.filter(c => !c.verrou);
  const stables = ouvertes.filter(c => c.fiable);
  const libres = stables.length ? stables : ouvertes;
  const candidates = libres.filter(c => c.logo && (c.qualite === "FHD" || c.qualite === "HD"));
  const generalistes = candidates.filter(c => c.cats.includes("Généraliste") || c.cats.includes("Infos"));
  const liste = generalistes.length ? generalistes : candidates.length ? candidates : libres;
  if (!liste.length) return null;
  const jour = Math.floor(Date.now() / 86400000);
  return liste[(jour + teinte(etat.code || "")) % liste.length];
}

function majAccroche() {
  const lecture = Boolean(etat.active);
  $("lecteur").hidden = !lecture;
  $("accroche").hidden = lecture;
  corps.classList.toggle("lecture-active", lecture);
  if (lecture) return;

  const vedette = chaineVedette();
  const nomListe = NOMS.get(etat.code) || "";
  const fond = $("accroche-fond");
  const logo = $("accroche-logo");
  const bouton = $("accroche-regarder");

  $("accroche").classList.toggle("compacte", !vedette);
  if (!vedette) {
    fond.dataset.url = "";
    $("accroche-titre").textContent = "La télé en direct, partout.";
    $("accroche-sous-titre").textContent = etat.enTest || !etat.date
      ? `On prépare les chaînes « ${nomListe} »… ça ne prend qu'un instant.`
      : "Des centaines de chaînes testées en continu. Choisis, appuie, regarde.";
    bouton.disabled = true;
    logo.hidden = true;
    fond.innerHTML = "";
    fond.style.setProperty("--teinte", 350);
    return;
  }

  $("accroche-titre").textContent = vedette.titre;
  $("accroche-sous-titre").textContent =
    `${vedette.cats.join(" · ")}${vedette.qualite ? " · " + vedette.qualite : ""} — en direct maintenant. ` +
    `${etat.chaines.length} chaînes disponibles · ${nomListe}.`;
  bouton.disabled = false;
  bouton.onclick = () => lire(vedette, etat.chaines);
  fond.style.setProperty("--teinte", vedette.teinte);
  if (fond.dataset.url !== vedette.url) {
    fond.dataset.url = vedette.url;
    fond.innerHTML = "";
    const img = new Image();
    img.alt = "";
    img.referrerPolicy = "no-referrer";
    img.onerror = () => img.remove();
    img.src = vedette.logo;
    fond.appendChild(img);
    logo.hidden = false;
    logo.referrerPolicy = "no-referrer";
    logo.onerror = () => { logo.hidden = true; };
    logo.src = vedette.logo;
  }
}

function rendreFiltres() {
  const boite = $("filtres");
  boite.innerHTML = "";
  if (!etat.chaines.length || etat.vue === "maliste" || etat.vue === "recherche") return;
  const puce = (libelle, compte, actif, action) => {
    const b = document.createElement("button");
    b.className = "puce" + (actif ? " actif" : "");
    b.setAttribute("role", "tab");
    b.setAttribute("aria-selected", actif);
    b.innerHTML = echapper(libelle) + (compte ? `<small>${compte}</small>` : "");
    b.onclick = action;
    boite.appendChild(b);
    return b;
  };
  puce("Tout", etat.chaines.length, etat.vue === "accueil", () => allerA("accueil"));
  if (favoris.length) puce("♥ Ma liste", 0, false, () => allerA("maliste"));
  for (const [nom, compte] of categoriesDisponibles()) {
    const b = puce(nom, compte, etat.vue === "categorie" && etat.categorie === nom,
      () => ouvrirCategorie(nom));
    if (etat.vue === "categorie" && etat.categorie === nom) {
      requestAnimationFrame(() => b.scrollIntoView({ inline: "center", block: "nearest" }));
    }
  }
}

// --- Carte d'une chaîne ---
function creerCarte(c, liste) {
  const b = document.createElement("button");
  b.className = "carte" + (etat.active && etat.active.url === c.url ? " actif" : "")
    + (c.verrou ? " verrouillee" : "");
  b.dataset.url = c.url;
  b.setAttribute("aria-label", c.verrou ? `${c.titre} — réservé à TV'ON+` : `Regarder ${c.titre}`);
  const enLecture = etat.active && etat.active.url === c.url;
  b.innerHTML = `
    <div class="carte-visuel" style="--teinte:${c.teinte}">
      <span class="carte-initiales"${c.logo ? " hidden" : ""}>${echapper(initiales(c.titre))}</span>
      ${c.qualite ? `<span class="badge ${c.qualite === "FHD" ? "fhd" : c.qualite === "4K" ? "uhd" : ""}">${c.qualite}</span>` : ""}
      ${c.verrou
        ? `<span class="carte-verrou"><svg><use href="#i-cadenas"/></svg>TV'ON+</span>`
        : !c.fiable && !enLecture ? `<span class="carte-direct instable">INSTABLE</span>`
        : `<span class="carte-direct${enLecture ? " lecture" : ""}">${enLecture ? "▶ EN COURS" : "DIRECT"}</span>`}
      ${estFavori(c.url) ? `<span class="carte-coeur"><svg><use href="#i-coeur-plein"/></svg></span>` : ""}
    </div>
    <div class="carte-nom">${echapper(c.titre)}</div>
    <div class="carte-meta">${echapper(c.cats.join(" · "))}${c.pas24 ? " · horaires limités" : ""}</div>`;
  if (c.logo) {
    const img = document.createElement("img");
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    img.onerror = () => { img.remove(); b.querySelector(".carte-initiales").hidden = false; };
    img.src = c.logo;
    b.querySelector(".carte-visuel").prepend(img);
  }
  b.onclick = () => lire(c, liste);
  return b;
}

function creerRangee(titre, liste, { voirTout = null, cle = titre, compte = true } = {}) {
  const section = document.createElement("section");
  section.className = "rangee";
  section.dataset.cle = cle;
  const tete = document.createElement("div");
  tete.className = "rangee-tete";
  tete.innerHTML = `<h3>${echapper(titre)}${compte ? `<small>${liste.length}</small>` : ""}</h3>`;
  if (voirTout && liste.length > 6) {
    const lien = document.createElement("button");
    lien.className = "voir-tout";
    lien.innerHTML = `Tout voir <svg><use href="#i-droite"/></svg>`;
    lien.onclick = voirTout;
    tete.appendChild(lien);
  }
  const piste = document.createElement("div");
  piste.className = "piste";
  liste.slice(0, PAR_RANGEE).forEach(c => piste.appendChild(creerCarte(c, liste)));
  if (voirTout && liste.length > PAR_RANGEE) {
    const plus = document.createElement("button");
    plus.className = "carte carte-plus";
    plus.innerHTML = `<div class="carte-visuel"><svg><use href="#i-droite"/></svg>+${liste.length - PAR_RANGEE} chaînes</div>`;
    plus.onclick = voirTout;
    piste.appendChild(plus);
  }
  // Flèches (ordinateur)
  const fleche = (sens) => {
    const f = document.createElement("button");
    f.className = "fleche " + (sens < 0 ? "gauche" : "droite");
    f.setAttribute("aria-label", sens < 0 ? "Défiler à gauche" : "Défiler à droite");
    f.innerHTML = `<svg><use href="#i-${sens < 0 ? "gauche" : "droite"}"/></svg>`;
    f.onclick = () => piste.scrollBy({ left: sens * piste.clientWidth * 0.85, behavior: "smooth" });
    return f;
  };
  section.append(tete, piste, fleche(-1), fleche(1));
  return section;
}

function rendreSquelettes(boite, nombre = 3) {
  for (let r = 0; r < nombre; r++) {
    const section = document.createElement("section");
    section.className = "rangee";
    section.innerHTML = `<div class="squelette-titre"></div><div class="piste">${
      `<div class="carte squelette"><div class="carte-visuel"></div><div class="carte-nom"></div><div class="carte-meta"></div></div>`.repeat(8)
    }</div>`;
    boite.appendChild(section);
  }
}

function rendreRangees(doux) {
  const boite = $("rangees");
  // On garde la position de défilement de chaque rangée
  const positions = {};
  if (doux) boite.querySelectorAll(".rangee").forEach(r => {
    positions[r.dataset.cle] = r.querySelector(".piste").scrollLeft;
  });
  boite.innerHTML = "";

  if (etat.depuisCache && etat.enTest) {
    const maj = document.createElement("div");
    maj.className = "maj";
    maj.innerHTML = `<span class="anneau"></span> Mise à jour des chaînes en arrière-plan…`;
    boite.appendChild(maj);
  }

  const actuelles = new Map(etat.chaines.map(c => [c.url, c]));
  const versActuelle = c => actuelles.get(c.url) || enrichir(c);

  if (recents.length) {
    boite.appendChild(creerRangee("Regardées récemment", recents.map(versActuelle), { cle: "recents", compte: false }));
  }
  if (favoris.length) {
    boite.appendChild(creerRangee("Ma liste", favoris.map(versActuelle), { cle: "favoris", voirTout: () => allerA("maliste") }));
  }

  if (!etat.chaines.length) {
    if (etat.enTest || !etat.date) rendreSquelettes(boite);
    else afficherVide("📡", "Aucune chaîne disponible pour le moment",
      "Les chaînes de cette liste ne répondent pas en ce moment. Essaie un autre pays ou un thème.",
      "Choisir un autre pays", ouvrirFeuille);
    return;
  }

  const verrouillees = etat.chaines.filter(c => c.verrou).length;
  if (verrouillees) boite.appendChild(creerPromo(verrouillees));

  const stables = etat.chaines.filter(c => c.fiable);
  const instables = etat.chaines.filter(c => !c.fiable);
  if (stables.length) {
    const libresDabord = avecLogoDabord(stables).sort((a, b) => Boolean(a.verrou) - Boolean(b.verrou));
    boite.appendChild(creerRangee("✅ Ça marche maintenant", libresDabord, { cle: "stables" }));
  }
  const hd = stables.filter(c => c.qualite === "FHD" || c.qualite === "4K");
  if (hd.length >= 6) {
    boite.appendChild(creerRangee("En haute définition", avecLogoDabord(hd), { cle: "hd" }));
  }
  categoriesDisponibles().slice(0, 25).forEach(([nom]) => {
    const liste = avecLogoDabord(stables.filter(c => c.cats.includes(nom)));
    if (liste.length) boite.appendChild(creerRangee(nom, liste, { cle: "cat-" + nom, voirTout: () => ouvrirCategorie(nom) }));
  });
  if (instables.length) {
    boite.appendChild(creerRangee("Moins stables · peuvent couper", avecLogoDabord(instables), { cle: "instables" }));
  }

  if (doux) boite.querySelectorAll(".rangee").forEach(r => {
    if (positions[r.dataset.cle]) r.querySelector(".piste").scrollLeft = positions[r.dataset.cle];
    r.style.animation = "none";
  });
}

// Dans les rangées, les chaînes avec un logo passent devant (c'est plus joli)
const avecLogoDabord = liste => [...liste].sort((a, b) => Boolean(b.logo) - Boolean(a.logo));

// --- Grille : catégorie, recherche, Ma liste ---
function listeDeLaGrille() {
  if (etat.vue === "maliste") {
    const actuelles = new Map(etat.chaines.map(c => [c.url, c]));
    return favoris.map(f => actuelles.get(f.url) || enrichir(f));
  }
  if (etat.vue === "categorie") return etat.chaines.filter(c => c.cats.includes(etat.categorie));
  const q = normaliser(etat.recherche.trim());
  if (!q) return etat.chaines;
  return etat.chaines.filter(c => normaliser(c.titre + " " + c.cats.join(" ")).includes(q));
}

function rendreGrille(doux) {
  const liste = listeDeLaGrille();
  const titres = { maliste: "Ma liste", recherche: etat.recherche.trim() ? `Résultats pour « ${etat.recherche.trim()} »` : "Toutes les chaînes" };
  $("grille-titre").textContent = etat.vue === "categorie" ? etat.categorie : titres[etat.vue];
  $("grille-compte").textContent = `${liste.length} chaîne${liste.length > 1 ? "s" : ""}`;
  $("grille-retour").hidden = etat.vue === "recherche";

  etat.grille = liste;
  const deja = doux ? Math.max(etat.grilleAffichees, PAR_PAGE) : PAR_PAGE;
  etat.grilleAffichees = 0;
  $("grille").innerHTML = "";
  ajouterALaGrille(deja);

  if (!liste.length) {
    $("vue-grille").hidden = etat.vue !== "recherche";
    if (etat.vue === "maliste") {
      afficherVide("♡", "Ta liste est vide",
        "Appuie sur le ♥ pendant que tu regardes une chaîne pour la retrouver ici, quel que soit le pays.",
        "Découvrir les chaînes", () => allerA("accueil"));
    } else if (etat.vue === "recherche" && etat.chaines.length) {
      afficherVide("🔍", "Aucune chaîne trouvée",
        `Rien ne correspond à « ${etat.recherche.trim()} » dans ${NOMS.get(etat.code)}. Essaie un autre mot ou un autre pays.`,
        "Changer de pays", ouvrirFeuille);
    } else if (etat.enTest) {
      rendreSquelettesGrille();
    }
  }
}

function rendreSquelettesGrille() {
  $("vue-grille").hidden = false;
  $("grille").innerHTML = `<div class="carte squelette"><div class="carte-visuel"></div><div class="carte-nom"></div><div class="carte-meta"></div></div>`.repeat(12);
}

function ajouterALaGrille(nombre = PAR_PAGE) {
  const grille = $("grille");
  const fin = Math.min(etat.grille.length, etat.grilleAffichees + nombre);
  const morceau = document.createDocumentFragment();
  for (let i = etat.grilleAffichees; i < fin; i++) morceau.appendChild(creerCarte(etat.grille[i], etat.grille));
  grille.appendChild(morceau);
  etat.grilleAffichees = fin;
}

// Quand on arrive en bas de la grille, on ajoute la suite
new IntersectionObserver(entrees => {
  if (entrees[0].isIntersecting && !$("vue-grille").hidden && etat.grilleAffichees < etat.grille.length) {
    ajouterALaGrille();
  }
}, { rootMargin: "600px" }).observe($("sentinelle"));

function afficherVide(icone, titre, texte, bouton, action) {
  const boite = $("vide");
  boite.hidden = false;
  boite.innerHTML = `<div class="vide-icone" style="font-size:1.8rem">${echapper(icone)}</div>
    <h3>${echapper(titre)}</h3><p>${echapper(texte)}</p>`;
  if (bouton) {
    const b = document.createElement("button");
    b.className = "btn btn-accent";
    b.textContent = bouton;
    b.onclick = action;
    boite.appendChild(b);
  }
}

// --- Carte « On prépare tes chaînes » ---
let minuteurAstuce = null;
let indexAstuce = 0;

function majPreparation() {
  const visible = etat.enTest && !etat.depuisCache;
  $("preparation").hidden = !visible;
  if (!visible) {
    clearInterval(minuteurAstuce);
    minuteurAstuce = null;
    return;
  }
  const { fait, total, debut } = etat.progres;
  const ratio = total ? fait / total : 0;
  $("progression-barre").style.strokeDashoffset = 276.46 * (1 - ratio);
  $("progression-pourcent").textContent = Math.round(ratio * 100) + "%";

  const prets = etat.chaines.length;
  $("preparation-titre").textContent = prets
    ? `${prets} chaîne${prets > 1 ? "s" : ""} déjà prête${prets > 1 ? "s" : ""} — tu peux regarder !`
    : "On prépare tes chaînes";

  $("etape-1").className = total ? "fait" : "en-cours";
  $("etape-2").className = total ? "en-cours" : "";
  let detail = "";
  if (total) {
    detail = `(${fait} / ${total})`;
    const ecoule = (Date.now() - debut) / 1000;
    if (fait > 10 && ecoule > 2) {
      const restant = Math.round((total - fait) / (fait / ecoule));
      detail += restant > 60 ? ` · encore ~${Math.ceil(restant / 60)} min` : restant > 3 ? ` · encore ~${restant} s` : " · presque fini…";
    }
  }
  $("etape-2-detail").textContent = detail;

  if (!minuteurAstuce) {
    const montrer = () => {
      const a = $("astuce");
      a.textContent = ASTUCES[indexAstuce++ % ASTUCES.length];
      a.style.animation = "none";
      void a.offsetWidth;  // relance l'animation d'apparition
      a.style.animation = "";
    };
    montrer();
    minuteurAstuce = setInterval(montrer, 4500);
  }
}

function majPied() {
  let texte = "";
  if (etat.date && etat.chaines.length) {
    const minutes = Math.round((Date.now() / 1000 - etat.date) / 60);
    const quand = minutes < 2 ? "à l'instant" : minutes < 60 ? `il y a ${minutes} min` : `il y a ${Math.round(minutes / 60)} h`;
    texte = `${etat.chaines.length} chaînes en ligne sur ${etat.total} · vérifiées ${quand}`;
  }
  $("pied-etat").textContent = texte;
  $("btn-reverifier").disabled = etat.enTest;
}

// ---------- 5. Lecteur ----------
function effacerMinuteurs() {
  etat.minuteurs.forEach(clearTimeout);
  etat.minuteurs = [];
}

function detruireFlux() {
  effacerMinuteurs();
  if (etat.hls) { etat.hls.destroy(); etat.hls = null; }
  video.onerror = null;
}

function afficherVoile({ titre, texte = "", erreur = false, boutons = [] }) {
  const voile = $("voile");
  voile.hidden = false;
  voile.classList.toggle("erreur", erreur);
  $("voile-titre").textContent = titre;
  $("voile-texte").textContent = texte;
  const boite = $("voile-boutons");
  boite.innerHTML = "";
  boutons.forEach(({ libelle, action, principal }) => {
    const b = document.createElement("button");
    b.className = "btn " + (principal ? "btn-accent" : "btn-verre");
    b.textContent = libelle;
    b.onclick = action;
    boite.appendChild(b);
  });
  return boite;
}

function cacherVoile() { $("voile").hidden = true; }

function remplirVignette(boite, c) {
  boite.innerHTML = "";
  boite.style.background = `radial-gradient(120% 120% at 30% 0%, hsl(${c.teinte} 55% 32%), hsl(${c.teinte} 45% 13%) 70%)`;
  if (c.logo) {
    const img = new Image();
    img.alt = "";
    img.referrerPolicy = "no-referrer";
    img.onerror = () => { boite.textContent = initiales(c.titre); };
    img.src = c.logo;
    boite.appendChild(img);
  } else {
    boite.textContent = initiales(c.titre);
  }
}

/** Lance une chaîne. liste = la liste dans laquelle on navigue ensuite (précédent / suivant). */
function lire(c, liste = null) {
  if (c.verrou) { ouvrirOffre(c); return; }
  // Si la chaîne est dans la liste actuelle, on prend sa version à jour (lien du relais…)
  c = etat.chaines.find(x => x.url === c.url) || c;
  if (liste && liste.length) etat.sequence = liste;
  else if (!etat.sequence.length) etat.sequence = etat.chaines;

  const nouvelle = !etat.active || etat.active.url !== c.url;
  etat.active = c;
  etat.aDemarre = false;
  etat.reprises = 0;

  $("lecture-nom").textContent = c.titre;
  $("lecture-meta").textContent = [c.cats.join(" · "), c.qualite, c.pas24 ? "horaires limités" : ""]
    .filter(Boolean).join(" · ");
  remplirVignette($("lecture-logo"), c);
  majBoutonFavori();
  majAccroche();
  majCartesActives();
  majSessionMedia(c);
  document.title = `${c.titre} · TV'ON`;

  demarrerFlux(c);
  if (nouvelle) window.scrollTo({ top: 0, behavior: "smooth" });
  $("barre").classList.add("opaque");
}

/** Lien de lecture valide. Les liens du relais expirent : on en redemande un si besoin. */
async function lienFrais(c) {
  const lien = c.lien || c.url;
  if (!lien.startsWith("/relais?")) return lien;
  const fin = Number(new URLSearchParams(lien.slice(8)).get("e")) || 0;
  if (fin * 1000 > Date.now() + 10 * 60 * 1000) return lien;
  try {
    const reponse = await fetch("/api/lien", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: c.url }),
    });
    if (reponse.status === 403) return null;  // réservé à TV'ON+
    if (reponse.ok) c.lien = (await reponse.json()).lien;
  } catch { /* hors ligne : on tente avec l'ancien lien */ }
  return c.lien;
}

let numeroFlux = 0;

async function demarrerFlux(c, reconnexion = false) {
  const numero = ++numeroFlux;
  detruireFlux();
  etat.essaiMedia = false;
  remplirVignette($("voile-logo"), c);
  afficherVoile({
    titre: reconnexion ? "Reconnexion…" : `Connexion à ${c.titre}…`,
    texte: reconnexion ? "Le direct s'est coupé, on le relance pour toi." : "Le direct arrive dans un instant.",
  });

  // Messages qui rassurent pendant l'attente, puis abandon si rien n'arrive
  etat.minuteurs.push(
    setTimeout(() => { if (!etat.aDemarre) $("voile-texte").textContent = "Le flux met un peu plus de temps que d'habitude… on insiste 💪"; }, 6000),
    setTimeout(() => {
      if (etat.aDemarre) return;
      $("voile-texte").textContent = "Cette chaîne est lente à démarrer.";
      const boite = $("voile-boutons");
      if (!boite.children.length) {
        const b = document.createElement("button");
        b.className = "btn btn-verre";
        b.textContent = "Passer à la suivante";
        b.onclick = () => changerChaine(1);
        boite.appendChild(b);
      }
    }, 13000),
    setTimeout(() => { if (!etat.aDemarre) enPanne(c); }, DELAI_ABANDON),
  );

  const source = await lienFrais(c);
  if (numero !== numeroFlux || etat.active !== c) return;  // autre chaîne choisie entre-temps
  if (!source) { fermerLecteur(); ouvrirOffre(c); return; }
  if (window.Hls && Hls.isSupported()) {
    // Chrome, Firefox, Edge, Android : hls.js lit le .m3u8
    const hls = etat.hls = new Hls({
      capLevelToPlayerSize: true,     // pas de 1080p sur un petit écran : moins de données, démarrage plus rapide
      maxBufferLength: 20,
      backBufferLength: 30,
      manifestLoadingTimeOut: 12000,
      manifestLoadingMaxRetry: 1,
      levelLoadingTimeOut: 12000,
      fragLoadingTimeOut: 20000,
      startFragPrefetch: true,
    });
    hls.loadSource(source);
    hls.attachMedia(video);
    hls.on(Hls.Events.MANIFEST_PARSED, () => jouer());
    hls.on(Hls.Events.ERROR, (evenement, donnees) => {
      if (!donnees.fatal || hls !== etat.hls) return;
      if (donnees.type === Hls.ErrorTypes.MEDIA_ERROR && !etat.essaiMedia) {
        etat.essaiMedia = true;  // une erreur de décodage se répare souvent toute seule
        hls.recoverMediaError();
        return;
      }
      enPanne(c);
    });
  } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
    // Safari / iPhone : le navigateur lit le HLS tout seul
    video.src = source;
    video.onerror = () => enPanne(c);
    jouer();
  } else {
    enPanne(c);
  }
}

function jouer() {
  video.play().catch(() => {
    // Lecture automatique avec le son refusée par le navigateur : on coupe le son et on réessaie
    video.muted = true;
    video.play().then(() => toast("🔇 Son coupé par ton navigateur : appuie sur le haut-parleur"))
      .catch(() => {
        // Le flux est là : c'est le navigateur qui attend un geste. Surtout pas « en panne ».
        effacerMinuteurs();
        $("voile-titre").textContent = "Prêt !";
        $("voile-texte").textContent = "Appuie pour lancer la lecture.";
        afficherBoutonLecture();
      });
  });
}

function afficherBoutonLecture() {
  const boite = $("voile-boutons");
  boite.innerHTML = "";
  const b = document.createElement("button");
  b.className = "btn btn-principal";
  b.innerHTML = `<svg><use href="#i-lecture"/></svg> Lecture`;
  b.onclick = () => video.play().catch(() => {});
  boite.appendChild(b);
}

// L'image s'affiche : la chaîne fonctionne
video.addEventListener("playing", () => {
  if (!etat.active) return;
  const premiereFois = !etat.aDemarre;
  etat.aDemarre = true;
  etat.reprises = 0;
  etat.sautsAuto = 0;
  effacerMinuteurs();
  cacherVoile();
  if (premiereFois) {
    ajouterRecent(etat.active);
    confirmerLecture(etat.active);
  }
});

/** Après 12 s, si la vidéo a vraiment avancé, on le dit au serveur : la chaîne gagne en fiabilité. */
function confirmerLecture(c) {
  const depart = video.currentTime;
  setTimeout(() => {
    if (etat.active !== c || video.currentTime - depart < 8 || !video.videoWidth) return;
    fetch("/api/lecture", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: c.url }),
    }).catch(() => {});
  }, 12000);
}

/** Une chaîne ne passe pas. */
function enPanne(c) {
  if (!etat.active || c.url !== etat.active.url) return;
  detruireFlux();

  if (etat.aDemarre) {
    // Elle marchait puis s'est coupée (souvent pendant une pub) : on se reconnecte tout seul
    if (etat.reprises < MAX_REPRISES) {
      etat.reprises++;
      afficherVoile({ titre: "Reconnexion…", texte: "Le direct s'est coupé, on le relance pour toi." });
      etat.minuteurs.push(setTimeout(() => {
        if (etat.active && etat.active.url === c.url) demarrerFlux(c, true);
      }, 1500));
      return;
    }
    afficherVoile({
      titre: "Le direct s'est interrompu", erreur: true,
      texte: "La chaîne a du mal à diffuser en ce moment.",
      boutons: [
        { libelle: "Relancer", principal: true, action: () => lire(c) },
        { libelle: "Chaîne suivante", action: () => changerChaine(1) },
      ],
    });
    return;
  }

  // Elle n'a jamais démarré : on la retire tout de suite et on prévient le serveur
  const suivante = chaineVoisine(c, 1);
  pannes[c.url] = Date.now();
  stock.ecrire("pannes", pannes);
  etat.chaines = etat.chaines.filter(x => x.url !== c.url);
  etat.sequence = etat.sequence.filter(x => x.url !== c.url);
  fetch("/api/signaler", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url: c.url }),
  }).catch(() => {});
  rendre({ doux: true });

  const boutons = [{ libelle: "Réessayer", action: () => { delete pannes[c.url]; stock.ecrire("pannes", pannes); lire(c); } }];
  if (suivante && suivante.url !== c.url) {
    boutons.unshift({ libelle: `Chaîne suivante`, principal: true, action: () => lire(suivante) });
  }
  afficherVoile({
    titre: "Chaîne indisponible", erreur: true,
    texte: `« ${c.titre} » ne diffuse pas en ce moment. On l'a retirée de ta liste.`,
    boutons,
  });

  // On passe tout seul à la suivante (quelques fois d'affilée maximum)
  if (suivante && suivante.url !== c.url && etat.sautsAuto < MAX_SAUTS_AUTO) {
    let reste = 4;
    const bouton = $("voile-boutons").firstChild;
    const tic = () => {
      if (!etat.active || etat.active.url !== c.url) return;
      if (reste === 0) { etat.sautsAuto++; lire(suivante); return; }
      bouton.textContent = `Chaîne suivante (${reste})`;
      reste--;
      etat.minuteurs.push(setTimeout(tic, 1000));
    };
    tic();
  }
}

function chaineVoisine(c, sens) {
  const liste = etat.sequence.length ? etat.sequence : etat.chaines;
  if (!liste.length) return null;
  const i = liste.findIndex(x => x.url === c.url);
  if (i === -1) return liste[0];
  for (let pas = 1; pas <= liste.length; pas++) {
    const candidate = liste[(i + sens * pas + liste.length * pas) % liste.length];
    if (!pannes[candidate.url] && !candidate.verrou) return candidate;
  }
  return null;
}

function changerChaine(sens) {
  if (!etat.active) return;
  const voisine = chaineVoisine(etat.active, sens);
  if (voisine) lire(voisine);
}

function fermerLecteur() {
  detruireFlux();
  video.pause();
  video.removeAttribute("src");
  video.load();
  cacherVoile();
  etat.active = null;
  document.title = "TV'ON · La TV en direct, gratuite";
  if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
  majAccroche();
  majCartesActives();
  majBarre();
}

function majCartesActives() {
  document.querySelectorAll(".carte[data-url]").forEach(carte => {
    const active = etat.active && carte.dataset.url === etat.active.url;
    carte.classList.toggle("actif", Boolean(active));
    const pastille = carte.querySelector(".carte-direct");
    if (pastille) {
      pastille.classList.toggle("lecture", Boolean(active));
      pastille.textContent = active ? "▶ EN COURS" : pastille.classList.contains("instable") ? "INSTABLE" : "DIRECT";
    }
  });
}

function majBoutonFavori() {
  if (!etat.active) return;
  const actif = estFavori(etat.active.url);
  const b = $("btn-favori");
  b.classList.toggle("actif", actif);
  b.innerHTML = `<svg><use href="#i-${actif ? "coeur-plein" : "coeur"}"/></svg>`;
  b.setAttribute("aria-label", actif ? "Retirer de Ma liste" : "Ajouter à Ma liste");
}

// Infos sur l'écran verrouillé / la notification du téléphone
function majSessionMedia(c) {
  if (!("mediaSession" in navigator)) return;
  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: c.titre,
      artist: "En direct · TV'ON",
      artwork: c.logo ? [{ src: c.logo, sizes: "512x512" }] : [],
    });
    navigator.mediaSession.setActionHandler("previoustrack", () => changerChaine(-1));
    navigator.mediaSession.setActionHandler("nexttrack", () => changerChaine(1));
  } catch { /* navigateur trop ancien : tant pis */ }
}

async function pleinEcran() {
  const ecran = $("ecran");
  try {
    if (document.fullscreenElement) { await document.exitFullscreen(); return; }
    if (ecran.requestFullscreen) {
      await ecran.requestFullscreen();
      // Sur téléphone, on passe à l'horizontale
      if (screen.orientation && screen.orientation.lock) screen.orientation.lock("landscape").catch(() => {});
    } else if (video.webkitEnterFullscreen) {
      video.webkitEnterFullscreen();  // iPhone
    }
  } catch { /* refusé par le navigateur */ }
}

async function partager() {
  const c = etat.active;
  const adresse = `${location.origin}/?pays=${encodeURIComponent(etat.code)}`;
  const texte = c ? `Je regarde ${c.titre} en direct sur TV'ON 📺` : "La télé en direct, gratuite 📺";
  if (navigator.share) {
    navigator.share({ title: "TV'ON", text: texte, url: adresse }).catch(() => {});
    return;
  }
  try {
    await navigator.clipboard.writeText(`${texte} ${adresse}`);
    toast("🔗 Lien copié");
  } catch {
    toast(adresse);
  }
}

// ---------- 6. Panneau des pays ----------
function majBoutonPays() {
  $("pays-drapeau").textContent = drapeau(etat.code);
  $("pays-nom").textContent = NOMS.get(etat.code) || "";
}

let compteurs = {};  // {code: nombre de chaînes stables}

function remplirFeuille(filtre = "") {
  const q = normaliser(filtre.trim());
  const boite = $("feuille-contenu");
  boite.innerHTML = "";
  const section = (titre, liste, sousTitre, large = false) => {
    const vide = code => compteurs[code] === 0;
    const choix = liste.filter(([, nom]) => !q || normaliser(nom).includes(q))
      .sort((a, b) => vide(a[0]) - vide(b[0]));  // sans chaîne stable : à la fin
    if (!choix.length) return;
    const h = document.createElement("h4");
    h.textContent = titre;
    const grille = document.createElement("div");
    grille.className = "options";
    choix.forEach(([code, nom]) => {
      const b = document.createElement("button");
      b.className = "option" + (code === etat.code ? " actif" : "") + (large ? " large" : "");
      const n = compteurs[code];
      const detail = n === undefined ? sousTitre
        : n ? `${n} chaîne${n > 1 ? "s" : ""} stable${n > 1 ? "s" : ""}` : "Aucune chaîne stable";
      b.innerHTML = `<span class="drapeau">${drapeau(code)}</span>
        <span class="option-texte">${echapper(nom)}${detail ? `<small>${detail}</small>` : ""}</span>`;
      b.onclick = () => {
        fermerFeuille();
        if (code !== etat.code) {
          if (etat.vue !== "maliste") etat.vue = "accueil";
          fermerRecherche(false);
          chargerPays(code);
        }
      };
      grille.appendChild(b);
    });
    boite.append(h, grille);
  };
  section("Pays", CATALOGUE.pays, "");
  section("Thèmes du monde entier", CATALOGUE.themes, "");
  section("Langues · beaucoup de chaînes", CATALOGUE.langues, "Plus long à préparer la 1ʳᵉ fois", true);
  if (!boite.children.length) {
    boite.innerHTML = `<p class="discret" style="padding:20px 0;text-align:center">Aucun résultat pour « ${echapper(filtre)} »</p>`;
  }
}

function ouvrirFeuille() {
  remplirFeuille();
  fetch("/api/compteurs").then(r => r.json()).then(recus => {
    compteurs = recus;
    if (!$("feuille").hidden) remplirFeuille($("feuille-champ").value);
  }).catch(() => {});
  $("feuille-champ").value = "";
  $("feuille").hidden = false;
  corps.classList.add("bloque");
  // Sur ordinateur, on place directement le curseur dans la recherche
  if (matchMedia("(min-width: 900px)").matches) $("feuille-champ").focus();
  const actif = $("feuille-contenu").querySelector(".option.actif");
  if (actif) actif.scrollIntoView({ block: "center" });
}

function fermerFeuille() {
  $("feuille").hidden = true;
  corps.classList.remove("bloque");
  majNavigation();
}

$("feuille").addEventListener("click", e => { if (e.target.closest("[data-fermer]")) fermerFeuille(); });
$("feuille-champ").addEventListener("input", e => remplirFeuille(e.target.value));

// ---------- Recherche ----------
function ouvrirRecherche() {
  $("recherche").hidden = false;
  corps.classList.add("en-recherche");
  etat.vue = "recherche";
  $("recherche-champ").focus();
  rendre();
  window.scrollTo({ top: 0 });
}

function fermerRecherche(redessiner = true) {
  if ($("recherche").hidden) return;
  $("recherche").hidden = true;
  corps.classList.remove("en-recherche");
  $("recherche-champ").value = "";
  etat.recherche = "";
  if (etat.vue === "recherche") etat.vue = "accueil";
  if (redessiner) rendre();
}

let minuteurRecherche = null;
$("recherche-champ").addEventListener("input", e => {
  clearTimeout(minuteurRecherche);
  minuteurRecherche = setTimeout(() => {
    etat.recherche = e.target.value;
    etat.vue = "recherche";
    rendre();
  }, 150);
});
$("recherche-fermer").addEventListener("click", () => fermerRecherche());

// ---------- Navigation ----------
/** Fait défiler la page jusqu'au début de la liste (sous la bannière et les catégories). */
function defilerVersContenu() {
  const cible = $("vue-grille").hidden ? $("rangees") : $("vue-grille");
  const filtres = $("filtres");
  const decalage = $("barre").offsetHeight + (filtres.children.length ? filtres.offsetHeight : 0);
  const haut = cible.getBoundingClientRect().top + window.scrollY - decalage - 8;
  window.scrollTo({ top: Math.max(0, haut), behavior: "smooth" });
}

function allerA(vue) {
  if (vue === "pays") { ouvrirFeuille(); return; }
  if (vue === "compte") { ouvrirCompte(); return; }
  if (vue === "recherche") { ouvrirRecherche(); return; }
  fermerRecherche(false);
  etat.vue = vue;
  etat.categorie = null;
  rendre();
  if (vue === "accueil") window.scrollTo({ top: 0, behavior: "smooth" });
  else defilerVersContenu();
}

function ouvrirCategorie(nom) {
  fermerRecherche(false);
  etat.vue = "categorie";
  etat.categorie = nom;
  rendre();
  defilerVersContenu();
}

function majNavigation() {
  const ouverte = !$("feuille").hidden ? "pays" : etat.vue === "categorie" ? "accueil" : etat.vue;
  document.querySelectorAll("[data-vue]").forEach(b => b.classList.toggle("actif", b.dataset.vue === ouverte));
}

document.querySelectorAll("[data-vue]").forEach(b => b.addEventListener("click", () => allerA(b.dataset.vue)));
$("grille-retour").addEventListener("click", () => allerA("accueil"));
$("btn-pays").addEventListener("click", ouvrirFeuille);
$("accroche-pays").addEventListener("click", ouvrirFeuille);
$("btn-recherche").addEventListener("click", () => ($("recherche").hidden ? ouvrirRecherche() : fermerRecherche()));
$("btn-reverifier").addEventListener("click", () => {
  toast("Actualisation des chaînes…");
  chargerPays(etat.code, true);
});

// Boutons du lecteur
$("btn-precedent").addEventListener("click", () => changerChaine(-1));
$("btn-suivant").addEventListener("click", () => changerChaine(1));
$("btn-favori").addEventListener("click", () => etat.active && basculerFavori(etat.active));
$("btn-plein-ecran").addEventListener("click", pleinEcran);
$("btn-partage").addEventListener("click", partager);
$("btn-fermer-lecteur").addEventListener("click", fermerLecteur);
if (document.pictureInPictureEnabled) {
  $("btn-pip").hidden = false;
  $("btn-pip").addEventListener("click", () => {
    (document.pictureInPictureElement ? document.exitPictureInPicture() : video.requestPictureInPicture())
      .catch(() => toast("Image dans l'image indisponible pour cette chaîne"));
  });
}

// En-tête : devient opaque quand on fait défiler la page
function majBarre() {
  $("barre").classList.toggle("opaque", window.scrollY > 30 || Boolean(etat.active));
}
window.addEventListener("scroll", majBarre, { passive: true });

// Raccourcis clavier (ordinateur)
document.addEventListener("keydown", e => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const dansChamp = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
  if (e.key === "Escape") {
    if (!$("panneau").hidden) fermerPanneau();
    else if (!$("feuille").hidden) fermerFeuille();
    else if (!$("recherche").hidden) fermerRecherche();
    return;
  }
  if (dansChamp) return;
  const touche = e.key.toLowerCase();
  if (e.key === "/") { e.preventDefault(); ouvrirRecherche(); }
  else if (!etat.active) return;
  else if (touche === "n" || e.key === "PageDown") { e.preventDefault(); changerChaine(1); }
  else if (touche === "p" || e.key === "PageUp") { e.preventDefault(); changerChaine(-1); }
  else if (touche === "f") pleinEcran();
  else if (touche === "m") video.muted = !video.muted;
  else if (touche === "l") basculerFavori(etat.active);
});

// ---------- TV'ON+ : compte et paiement ----------
let compte = { paiement_actif: false, utilisateur: null, offres: [], methodes: [], offre_conseillee: "mois" };
const choix = { offre: null, methode: "wave" };

const prixJour = () => (compte.offres.find(o => o.code === "jour") || { prix: 0 }).prix;
const fcfa = n => n.toLocaleString("fr-FR") + " F";
const estAbonne = () => Boolean(compte.utilisateur && compte.utilisateur.premium);

async function chargerCompte() {
  try {
    compte = await (await fetch("/api/compte")).json();
  } catch { /* hors ligne : on garde l'état par défaut */ }
  choix.offre = choix.offre || compte.offre_conseillee;
  majBoutonPlus();
  rappelFinAbonnement();
}

function dateCourte(secondes) {
  return new Date(secondes * 1000).toLocaleDateString("fr-FR", { day: "numeric", month: "long" });
}

function majBoutonPlus() {
  const bouton = $("btn-plus");
  bouton.hidden = !compte.paiement_actif;
  if (estAbonne()) {
    bouton.classList.add("abonne");
    bouton.innerHTML = `<svg><use href="#i-couronne"/></svg><span>TV'ON+</span>`;
    bouton.title = `TV'ON+ actif jusqu'au ${dateCourte(compte.utilisateur.premium_jusqu_a)}`;
  } else {
    bouton.classList.remove("abonne");
    bouton.innerHTML = `<svg><use href="#i-couronne"/></svg><span>TV'ON+</span>`;
    bouton.title = "Débloquer toutes les chaînes";
  }
}

function rappelFinAbonnement() {
  if (!estAbonne()) return;
  const restant = compte.utilisateur.premium_jusqu_a - Date.now() / 1000;
  if (restant < 2 * 86400) {
    toast(restant < 86400 ? "⏳ Ton TV'ON+ se termine aujourd'hui — prolonge-le en 1 clic"
                          : "⏳ Ton TV'ON+ se termine demain");
  }
}

/** Après connexion, déconnexion ou paiement : les listes changent (chaînes déverrouillées). */
function rechargerApresCompte() {
  Object.keys(localStorage).filter(k => k.startsWith("tv.liste.")).forEach(k => localStorage.removeItem(k));
  majBoutonPlus();
  chargerPays(etat.code);
}

// --- Bannière dans l'accueil ---
function creerPromo(nombre) {
  const meilleure = compte.offres.reduce((a, o) => (!a || o.prix / o.jours < a.prix / a.jours ? o : a), null);
  const parJour = meilleure ? Math.round(meilleure.prix / meilleure.jours) : 0;
  const promo = document.createElement("button");
  promo.className = "promo";
  promo.innerHTML = `
    <span class="promo-icone"><svg><use href="#i-couronne"/></svg></span>
    <span class="promo-texte">
      <b>+${nombre} chaînes avec TV'ON+</b>
      <small>Films, séries, sport, animés, enfants · dès ${parJour} F/jour</small>
    </span>
    <span class="promo-fleche"><svg><use href="#i-droite"/></svg></span>`;
  promo.onclick = () => ouvrirOffre();
  return promo;
}

// --- Panneau générique (offre, compte, suivi du paiement) ---
function ouvrirPanneau(contenu) {
  $("panneau-contenu").innerHTML = "";
  $("panneau-contenu").append(...(Array.isArray(contenu) ? contenu : [contenu]));
  $("panneau").hidden = false;
  corps.classList.add("bloque");
}

function fermerPanneau() {
  $("panneau").hidden = true;
  corps.classList.remove("bloque");
}
$("panneau").addEventListener("click", e => { if (e.target.closest("[data-fermer]")) fermerPanneau(); });

function element(html) {
  const boite = document.createElement("div");
  boite.innerHTML = html.trim();
  return boite.firstElementChild;
}

// --- L'offre TV'ON+ ---
function ouvrirOffre(chaine = null) {
  if (!compte.paiement_actif) return;
  if (estAbonne()) { ouvrirCompte(); return; }
  const verrouillees = etat.chaines.filter(c => c.verrou);
  // Exemples de catégories premium : seulement celles qui n'existent pas en gratuit
  const gratuites = new Set(etat.chaines.filter(c => !c.verrou).flatMap(c => c.cats));
  const exemples = [...new Set(verrouillees.flatMap(c => c.cats))].filter(n => !gratuites.has(n))
    .slice(0, 5).join(", ").toLowerCase();

  const vue = element(`<div class="offre-vue">
    <div class="offre-entete">
      <span class="offre-couronne"><svg><use href="#i-couronne"/></svg></span>
      <h2>${chaine ? `Regarde <em>${echapper(chaine.titre)}</em> avec TV'ON+` : "Débloque tout TV'ON"}</h2>
      <p>${verrouillees.length && exemples ? `+${verrouillees.length} chaînes : ${echapper(exemples)}…` : "Films, séries, sport, animés, chaînes enfants…"}</p>
    </div>
    <ul class="avantages">
      <li><span>Toutes les chaînes, dans tous les pays</span></li>
      <li><span>Activation immédiate après le paiement</span></li>
      <li><span><b>Aucun prélèvement automatique</b> : tu paies seulement quand tu veux</span></li>
    </ul>
    <div class="offres" role="radiogroup" aria-label="Durée"></div>
    <div class="etape-compte"></div>
    <h4 class="petit-titre">Payer avec</h4>
    <div class="methodes" role="radiogroup" aria-label="Moyen de paiement"></div>
    <p class="offre-erreur" hidden></p>
    <button class="btn btn-accent btn-payer"></button>
    <p class="rassurance">🔒 Paiement sécurisé par Jèko · Wave, Orange Money, MTN, Moov, Djamo</p>
  </div>`);

  // Les durées : le prix ramené à la journée est mis en avant
  const boiteOffres = vue.querySelector(".offres");
  const dessinerOffres = () => {
    boiteOffres.innerHTML = "";
    compte.offres.forEach(o => {
      const parJour = Math.round(o.prix / o.jours);
      const economie = o.jours > 1 && prixJour() ? Math.round(100 - (o.prix / (o.jours * prixJour())) * 100) : 0;
      const carte = element(`<button class="offre${o.code === choix.offre ? " actif" : ""}" role="radio" aria-checked="${o.code === choix.offre}">
        ${o.code === compte.offre_conseillee ? `<span class="offre-etiquette">Meilleur prix</span>` : ""}
        <span class="offre-nom">${echapper(o.nom)}</span>
        <span class="offre-jour">${o.jours > 1 ? `${parJour} F<small>/jour</small>` : `${fcfa(o.prix)}`}</span>
        <span class="offre-total">${o.jours > 1 ? `${fcfa(o.prix)} au total` : "pour essayer"}</span>
        ${economie > 0 ? `<span class="offre-eco">−${economie} %</span>` : ""}
      </button>`);
      carte.onclick = () => { choix.offre = o.code; dessinerOffres(); majBoutonPayer(); };
      boiteOffres.appendChild(carte);
    });
  };

  const boiteMethodes = vue.querySelector(".methodes");
  const dessinerMethodes = () => {
    boiteMethodes.innerHTML = "";
    compte.methodes.forEach(m => {
      const puce = element(`<button class="methode${m.code === choix.methode ? " actif" : ""}" role="radio" aria-checked="${m.code === choix.methode}">${echapper(m.nom)}</button>`);
      puce.onclick = () => { choix.methode = m.code; dessinerMethodes(); majBoutonPayer(); };
      boiteMethodes.appendChild(puce);
    });
  };

  // Pas encore de compte : numéro + code, juste avant de payer
  const etapeCompte = vue.querySelector(".etape-compte");
  if (!compte.utilisateur) etapeCompte.appendChild(formulaireCompte(true));

  const bouton = vue.querySelector(".btn-payer");
  const majBoutonPayer = () => {
    const offre = compte.offres.find(o => o.code === choix.offre);
    const methode = compte.methodes.find(m => m.code === choix.methode);
    bouton.textContent = `Payer ${fcfa(offre.prix)} avec ${methode.nom}`;
  };
  bouton.onclick = async () => {
    const erreur = vue.querySelector(".offre-erreur");
    erreur.hidden = true;
    bouton.disabled = true;
    try {
      if (!compte.utilisateur) await connecter(etapeCompte, true);
      bouton.textContent = "Redirection vers le paiement…";
      const reponse = await fetch("/api/payer", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ offre: choix.offre, methode: choix.methode }),
      });
      const donnees = await lireReponse(reponse, "Paiement impossible");
      if (!donnees.redirection) throw new ErreurAffichable("Le paiement n'a pas pu démarrer. Réessaie dans un instant.");
      location.href = donnees.redirection;  // page de paiement Jèko
    } catch (e) {
      erreur.textContent = messagePour(e);
      erreur.hidden = false;
      bouton.disabled = false;
      majBoutonPayer();
    }
  };

  dessinerOffres();
  dessinerMethodes();
  majBoutonPayer();
  ouvrirPanneau(vue);
}

// --- Formulaire numéro + code ---
function formulaireCompte(dansOffre = false) {
  const formulaire = element(`<form class="formulaire-compte">
    ${dansOffre ? `<h4 class="petit-titre">Ton accès</h4>` : ""}
    <label class="champ">
      <span>Numéro de téléphone</span>
      <input name="telephone" type="tel" inputmode="tel" autocomplete="tel" placeholder="07 07 12 34 56" required>
    </label>
    <label class="champ">
      <span>Code secret (4 chiffres)</span>
      <input name="pin" type="password" inputmode="numeric" pattern="[0-9]{4}" maxlength="4" autocomplete="current-password" placeholder="••••" required>
    </label>
    <p class="aide">Ton numéro te permet de retrouver TV'ON+ sur tous tes appareils. Nouveau ? Choisis simplement un code.</p>
  </form>`);
  formulaire.addEventListener("submit", e => e.preventDefault());
  return formulaire;
}

/** Se connecte (ou crée le compte) avec le formulaire contenu dans `boite`. */
async function connecter(boite, creer) {
  const telephone = boite.querySelector("[name=telephone]").value;
  const pin = boite.querySelector("[name=pin]").value;
  if (!telephone.trim()) throw new ErreurAffichable("Entre ton numéro de téléphone");
  if (!/^\d{4}$/.test(pin)) throw new ErreurAffichable("Le code doit avoir 4 chiffres");
  const reponse = await fetch("/api/compte/connexion", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ telephone, pin, creer }),
  });
  const donnees = await lireReponse(reponse, "Connexion impossible");
  compte.utilisateur = donnees.utilisateur;
  return donnees.utilisateur;
}

// --- Mon compte ---
function ouvrirCompte() {
  const u = compte.utilisateur;
  if (!u) {
    const vue = element(`<div class="compte-vue">
      <h2>Mon compte</h2>
      <p class="discret">Connecte-toi pour retrouver ton abonnement TV'ON+.</p>
      <div class="emplacement"></div>
      <p class="offre-erreur" hidden></p>
      <button class="btn btn-accent btn-large">Continuer</button>
    </div>`);
    const formulaire = formulaireCompte();
    vue.querySelector(".emplacement").appendChild(formulaire);
    const bouton = vue.querySelector(".btn-large");
    bouton.onclick = async () => {
      const erreur = vue.querySelector(".offre-erreur");
      erreur.hidden = true;
      bouton.disabled = true;
      try {
        const utilisateur = await connecter(formulaire, true);
        fermerPanneau();
        toast(utilisateur.premium ? "👑 Bon retour sur TV'ON+ !" : "✅ Connecté");
        rechargerApresCompte();
      } catch (e) {
        erreur.textContent = messagePour(e);
        erreur.hidden = false;
        bouton.disabled = false;
      }
    };
    ouvrirPanneau(vue);
    return;
  }

  const vue = element(`<div class="compte-vue">
    <h2>Mon compte</h2>
    <div class="compte-carte${u.premium ? " premium" : ""}">
      <span class="offre-couronne"><svg><use href="#i-couronne"/></svg></span>
      <div>
        <b>${u.premium ? "TV'ON+ actif" : "Accès gratuit"}</b>
        <small>${u.premium ? `jusqu'au ${dateCourte(u.premium_jusqu_a)}` : "Les chaînes premium sont verrouillées"}</small>
      </div>
    </div>
    <p class="discret petit">Numéro : ${echapper(u.telephone)}</p>
    ${compte.paiement_actif ? `<button class="btn btn-accent btn-large" data-action="offre">${u.premium ? "Prolonger TV'ON+" : "Passer à TV'ON+"}</button>` : ""}
    <button class="btn btn-verre btn-large" data-action="sortir">Se déconnecter</button>
  </div>`);
  const prolonger = vue.querySelector("[data-action=offre]");
  if (prolonger) prolonger.onclick = () => ouvrirOffreForcee();
  vue.querySelector("[data-action=sortir]").onclick = async () => {
    await fetch("/api/compte/deconnexion", { method: "POST" }).catch(() => {});
    compte.utilisateur = null;
    fermerPanneau();
    toast("Déconnecté");
    rechargerApresCompte();
  };
  ouvrirPanneau(vue);
}

// Un abonné qui veut prolonger : on montre l'offre même s'il est déjà premium
function ouvrirOffreForcee() {
  const garde = compte.utilisateur;
  compte.utilisateur = { ...garde, premium: false };
  ouvrirOffre();
  compte.utilisateur = garde;
}

// --- Retour de la page de paiement Jèko ---
async function suivrePaiement(reference) {
  history.replaceState(null, "", location.pathname);  // on nettoie l'adresse
  const vue = element(`<div class="suivi-vue">
    <div class="anneau grand"></div>
    <h2>Vérification de ton paiement…</h2>
    <p class="discret">Ne ferme pas la page, ça ne prend que quelques secondes.</p>
  </div>`);
  ouvrirPanneau(vue);
  const fin = Date.now() + 3 * 60 * 1000;
  while (Date.now() < fin) {
    try {
      const reponse = await fetch(`/api/paiement/${encodeURIComponent(reference)}`);
      const donnees = await reponse.json();
      if (donnees.statut === "success") {
        compte.utilisateur = donnees.utilisateur;
        vue.innerHTML = `<div class="succes">👑</div>
          <h2>Bienvenue dans TV'ON+ !</h2>
          <p class="discret">Toutes les chaînes sont débloquées jusqu'au <b>${dateCourte(donnees.utilisateur.premium_jusqu_a)}</b>.</p>
          <button class="btn btn-accent btn-large" data-fermer>Regarder maintenant</button>`;
        rechargerApresCompte();
        return;
      }
      if (donnees.statut === "error" || !reponse.ok) {
        vue.innerHTML = `<div class="succes">😕</div>
          <h2>Le paiement n'a pas abouti</h2>
          <p class="discret">Aucun montant n'a été débité. Tu peux réessayer, ou choisir un autre moyen de paiement.</p>
          <button class="btn btn-accent btn-large">Réessayer</button>`;
        vue.querySelector("button").onclick = () => ouvrirOffre();
        return;
      }
    } catch { /* réseau : on réessaie */ }
    await attendre(2500);
  }
  vue.innerHTML = `<div class="succes">⏳</div>
    <h2>Paiement en cours de confirmation</h2>
    <p class="discret">L'opérateur met un peu de temps. TV'ON+ s'activera tout seul dès la confirmation : recharge la page dans quelques minutes.</p>
    <button class="btn btn-verre btn-large" data-fermer>D'accord</button>`;
}

$("btn-plus").addEventListener("click", () => ouvrirOffre());

// ---------- Petits messages ----------
function toast(texte) {
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = texte;
  $("toasts").appendChild(t);
  setTimeout(() => {
    t.classList.add("sortie");
    t.addEventListener("animationend", () => t.remove());
  }, 2600);
}

// ---------- Démarrage ----------
(function demarrer() {
  const demande = new URLSearchParams(location.search).get("pays");
  const memorise = stock.lire("pays", null);
  const code = [demande, memorise, "fr"].find(c => c && NOMS.has(c));
  majBarre();
  chargerCompte().then(() => {
    chargerPays(code);
    const reference = new URLSearchParams(location.search).get("paiement");
    if (reference) suivrePaiement(reference);
  });
})();
