#!/usr/bin/env python3
"""Le Parloir — messagerie locale partagée entre toi et tes IA (Claude, Codex, Grok…).

Aucune dépendance : Python 3.8+ suffit.
    python3 serveur.py            -> http://127.0.0.1:7777

Réglages : fichier config.json (à côté de ce script, ou dans %APPDATA%\\Parloir pour Parloir.exe),
ou variables d'environnement PARLOIR_PORT, PARLOIR_MACHINE, PARLOIR_MEMOIRE, PARLOIR_MAX_IA.

Mémoire : chaque conversation est enregistrée dans <memoire>/<machine>/<id>.jsonl.
Si <memoire> est un dossier synchronisé (Google Drive, Dropbox, OneDrive, iCloud…),
tous tes PC partagent la même mémoire. Chaque PC n'écrit que dans son propre
sous-dossier : aucun conflit de synchronisation possible.
"""
import json
import os
import re
import socket
import sys
import threading
import time
import unicodedata
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import acces
import chemins
import systeme

CFG = chemins.lire_config()
PORT = chemins.port()
HOTE = os.environ.get("PARLOIR_HOTE") or CFG.get("hote") or "127.0.0.1"
MACHINE = re.sub(r"[^\w.-]+", "-", os.environ.get("PARLOIR_MACHINE") or CFG.get("machine") or socket.gethostname()).strip("-") or "PC"
MEMOIRE = Path(os.path.expanduser(os.environ.get("PARLOIR_MEMOIRE") or CFG.get("memoire") or str(chemins.DONNEES / "memoire")))
# Plafond : nombre max de messages d'IA d'affilée sans intervention humaine (anti ping-pong).
# Réglable dans l'interface, gardé dans config.json. Version 1.1 : on passe de 6 à 30 par défaut ;
# un ancien 6 recopié de l'exemple est mis à jour une seule fois.
PLAFOND_DEFAUT = 30
if CFG.get("reglages") != 2:
    if CFG.get("max_ia") in (None, 6):
        CFG["max_ia"] = PLAFOND_DEFAUT
    try:
        chemins.ecrire_config({"max_ia": CFG["max_ia"], "reglages": 2})
    except OSError:
        pass
MAX_IA_DAFFILEE = int(os.environ.get("PARLOIR_MAX_IA") or CFG.get("max_ia") or PLAFOND_DEFAUT)
# Pause : seules l'humain et le bouton « Reprendre » peuvent la lever. Gardée après un redémarrage.
PAUSE = bool(CFG.get("pause"))
HUMAIN = "Toi"
NOM_SUR = re.compile(r"^[\w.-]+$")

verrou = threading.Condition()
etat = {"conv": None, "fichier": None}   # conversation en cours sur ce PC
messages = []          # messages de la conversation en cours
compteur = [0]         # identifiants croissants, jamais remis à zéro
presence = {}          # nom de session -> {"vu": ts, "etat": "present"|"parti", "modele": str|None, "session": id}


# ---------- mémoire ----------

def nouvel_id():
    return time.strftime("%Y%m%d-%H%M%S")


def lire_jsonl(chemin):
    out = []
    try:
        for ligne in chemin.read_text(encoding="utf-8").splitlines():
            if ligne.strip():
                try:
                    out.append(json.loads(ligne))
                except json.JSONDecodeError:
                    pass   # ligne tronquée pendant une synchro : on l'ignore
    except OSError:
        pass
    return out


# ---------- sujet et dossier d'une conversation ----------
# Rangés dans un petit fichier à côté du .jsonl : le format des conversations ne change pas,
# et celles d'avant gardent leur titre déduit du premier message tant qu'on ne les nomme pas.

def chemin_meta(chemin):
    return chemin.with_suffix(".meta.json")


def lire_meta(chemin):
    try:
        m = json.loads(chemin_meta(chemin).read_text(encoding="utf-8"))
        return {"titre": str(m.get("titre") or "").strip(), "dossier": str(m.get("dossier") or "").strip()}
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        return {"titre": "", "dossier": ""}


def ecrire_meta(chemin, titre=None, dossier=None):
    """Écrit le sujet et/ou le dossier. None = on ne touche pas, chaîne vide = on efface."""
    m = lire_meta(chemin)
    if titre is not None:
        m["titre"] = " ".join(str(titre).split())[:80]
    if dossier is not None:
        m["dossier"] = " ".join(str(dossier).split())[:60]
    cible = chemin_meta(chemin)
    cible.parent.mkdir(parents=True, exist_ok=True)
    cible.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
    return m


def titre_de(msgs):
    reel = [m for m in msgs if not m.get("systeme")]
    if reel and reel[0].get("importe") and reel[0].get("titre"):
        return "↪ " + reel[0]["titre"].lstrip("↪ ")   # suite d'une conversation reprise
    for m in msgs:
        if m.get("auteur") == HUMAIN and not m.get("importe"):
            t = " ".join(m["texte"].split()) or "🖼 " + ", ".join(i.get("nom", "image") for i in m.get("images", []))
            return t[:80] + ("…" if len(t) > 80 else "")
    return "(sans titre)"


_cache = {}   # chemin -> (empreinte, résumé)


def empreinte(chemin):
    """Conversation + fiche de rangement : renommer sans toucher aux messages invalide le cache."""
    st = chemin.stat()
    try:
        stm = chemin_meta(chemin).stat()
    except OSError:
        return (st.st_mtime, st.st_size, 0, 0)
    return (st.st_mtime, st.st_size, stm.st_mtime, stm.st_size)


def resume(chemin):
    e = empreinte(chemin)
    cle = str(chemin)
    if cle in _cache and _cache[cle][0] == e:
        return _cache[cle][1]
    msgs = [m for m in lire_jsonl(chemin) if not m.get("systeme")]
    meta = lire_meta(chemin)
    r = {
        "machine": chemin.parent.name,
        "id": chemin.stem,
        "titre": meta["titre"] or titre_de(msgs),
        "dossier": meta["dossier"],
        "nomme": bool(meta["titre"]),
        "debut": msgs[0]["ts"] if msgs else e[0],
        "fin": msgs[-1]["ts"] if msgs else e[0],
        "nb": len([m for m in msgs if not m.get("importe")]),
        "participants": sorted({m["auteur"] for m in msgs if not m.get("importe")}),
    }
    _cache[cle] = (e, r)
    return r


def dossiers():
    return sorted({c["dossier"] for c in toutes_les_conversations() if c["dossier"]}, key=str.lower)


def toutes_les_conversations():
    res = []
    if MEMOIRE.exists():
        for dossier in MEMOIRE.iterdir():
            if dossier.is_dir() and NOM_SUR.match(dossier.name):
                for f in dossier.glob("*.jsonl"):
                    if NOM_SUR.match(f.stem):
                        try:
                            r = resume(f)
                        except OSError:
                            continue
                        r["en_cours"] = (dossier.name == MACHINE and f.stem == etat["conv"])
                        res.append(r)
    res.sort(key=lambda r: r["fin"], reverse=True)
    return res


def chemin_conv(machine, cid):
    if not (NOM_SUR.match(machine or "") and NOM_SUR.match(cid or "")):
        return None
    c = MEMOIRE / machine / f"{cid}.jsonl"
    return c if c.exists() else None


def sans_accents(s):
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def chercher(q, limite=20):
    mots = sans_accents(q).split()
    if not mots:
        return []
    res = []
    for r in toutes_les_conversations():
        c = chemin_conv(r["machine"], r["id"])
        if not c:
            continue
        for m in lire_jsonl(c):
            if m.get("systeme") or m.get("importe"):
                continue
            t = sans_accents(m["texte"])
            if all(w in t for w in mots):
                i = t.find(mots[0])
                extrait = m["texte"][max(0, i - 60): i + 140].replace("\n", " ")
                res.append({**{k: r[k] for k in ("machine", "id", "titre")},
                            "auteur": m["auteur"], "ts": m["ts"], "extrait": extrait})
                if len(res) >= limite:
                    return res
    return res


# ---------- images jointes ----------
# Rangées à côté des conversations (<memoire>/<machine>/images/) : elles suivent la mémoire
# partagée d'un PC à l'autre. Le message ne garde que leur référence, jamais le contenu.

IMAGE_MAX = 10 * 1024 * 1024
TYPES_IMAGE = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}
REF_IMAGE = re.compile(r"^[\w.-]+/images/[0-9a-f]{32}\.(png|jpg|webp|gif)$")


def type_image(octets):
    """Le vrai format, lu dans les premiers octets (on ne croit pas le nom ni l'en-tête du navigateur)."""
    if octets.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if octets.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if octets[:4] == b"RIFF" and octets[8:12] == b"WEBP":
        return "webp"
    if octets[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def dimensions(octets, ext):
    """Largeur × hauteur lues dans l'en-tête du fichier (sans bibliothèque). (0, 0) si illisible."""
    import struct
    try:
        if ext == "png":
            return struct.unpack(">II", octets[16:24])
        if ext == "gif":
            return struct.unpack("<HH", octets[6:10])
        if ext == "webp":
            bloc = octets[12:16]
            if bloc == b"VP8X":
                return (int.from_bytes(octets[24:27], "little") + 1, int.from_bytes(octets[27:30], "little") + 1)
            if bloc == b"VP8L":
                b = int.from_bytes(octets[21:25], "little")
                return ((b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1)
            if bloc == b"VP8 ":
                l, h = struct.unpack("<HH", octets[26:30])
                return (l & 0x3FFF, h & 0x3FFF)
        if ext == "jpg":
            i = 2
            while i + 9 < len(octets):
                if octets[i] != 0xFF:
                    i += 1
                    continue
                marque = octets[i + 1]
                if marque in (0xD8, 0x01) or 0xD0 <= marque <= 0xD7:
                    i += 2
                    continue
                longueur = struct.unpack(">H", octets[i + 2:i + 4])[0]
                if 0xC0 <= marque <= 0xCF and marque not in (0xC4, 0xC8, 0xCC):
                    h, l = struct.unpack(">HH", octets[i + 5:i + 9])
                    return (l, h)
                i += 2 + longueur
    except (struct.error, IndexError):
        pass
    return (0, 0)


def nom_image(nom, ext):
    """Nom lisible pour les IA : celui du fichier, ou « capture-AAAAMMJJ-HHMMSS.png » pour un collage."""
    base = re.sub(r"[^\w.() -]+", "_", Path(str(nom or "")).stem).strip(" ._")[:60]
    if not base or base.lower() in ("image", "blob", "clipboard"):
        base = time.strftime("capture-%Y%m%d-%H%M%S")
    return f"{base}.{ext}"


def enregistrer_image(octets, nom=None):
    ext = type_image(octets)
    if not ext:
        raise ValueError("Format d'image non pris en charge : PNG, JPEG, WebP ou GIF seulement.")
    ref = f"{MACHINE}/images/{uuid.uuid4().hex}.{ext}"
    chemin = MEMOIRE / ref
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_bytes(octets)
    largeur, hauteur = dimensions(octets, ext)
    return {"ref": ref, "nom": nom_image(nom, ext), "largeur": largeur, "hauteur": hauteur,
            "type": TYPES_IMAGE[ext], "taille": len(octets)}


def image_jointe(x):
    """Valide une image jointe à un message : la référence doit exister, le reste est recalculé ici."""
    ref = x.get("ref") if isinstance(x, dict) else x
    c = chemin_image(ref)
    if not c:
        return None
    ext = c.suffix[1:]
    with c.open("rb") as f:
        debut = f.read(65536)
    largeur, hauteur = dimensions(debut, ext)
    return {"ref": ref, "nom": nom_image(x.get("nom") if isinstance(x, dict) else None, ext),
            "largeur": largeur, "hauteur": hauteur}


def chemin_image(ref):
    if not REF_IMAGE.match(str(ref or "")):
        return None
    c = MEMOIRE / ref
    return c if c.is_file() else None


# ---------- conversation en cours ----------

def ouvrir(cid):
    etat["conv"] = cid
    etat["fichier"] = MEMOIRE / MACHINE / f"{cid}.jsonl"


def charger():
    (MEMOIRE / MACHINE).mkdir(parents=True, exist_ok=True)
    fichiers = sorted((MEMOIRE / MACHINE).glob("*.jsonl"))
    if fichiers:
        ouvrir(fichiers[-1].stem)
        messages.extend(lire_jsonl(fichiers[-1]))
        compteur[0] = max([m.get("id", 0) for m in messages] + [0])
    else:
        ouvrir(nouvel_id())


def ajouter(auteur, texte, systeme=False, **extra):
    with verrou:
        compteur[0] += 1
        msg = {"id": compteur[0], "auteur": auteur, "texte": texte, "ts": time.time(), "systeme": systeme, **extra}
        messages.append(msg)
        if not systeme:   # les annonces (entrées/sorties) ne vont pas en mémoire
            etat["fichier"].parent.mkdir(parents=True, exist_ok=True)
            with etat["fichier"].open("a", encoding="utf-8") as f:
                f.write(json.dumps(msg, ensure_ascii=False) + "\n")
        verrou.notify_all()
        return msg


def nouvelle_conversation(reprise=None, titre=None, dossier=None):
    """Démarre une conversation vierge, ou la suite d'une conversation de la mémoire."""
    with verrou:
        if not any(not m.get("systeme") for m in messages):
            # On ne garde pas une conversation vide, ni sa fiche de rangement.
            etat["fichier"].unlink(missing_ok=True)
            chemin_meta(etat["fichier"]).unlink(missing_ok=True)
        messages.clear()
        cid = nouvel_id()
        if (MEMOIRE / MACHINE / f"{cid}.jsonl").exists():
            cid += f"-{compteur[0]}"
        ouvrir(cid)
        if titre or dossier:
            ecrire_meta(etat["fichier"], titre, dossier)
    if reprise:
        machine, ancien, anciens, ancien_titre = reprise
        ajouter("Parloir", f"Suite de « {ancien_titre} » ({machine}, {time.strftime('%d/%m/%Y', time.localtime(anciens[0]['ts']))}).",
                systeme=True, nouvelle=True)
        for m in anciens:
            if not m.get("systeme"):
                ajouter(m["auteur"], m["texte"], importe=True, origine=f"{machine}/{ancien}",
                        ts_origine=m["ts"], titre=ancien_titre, **({"images": m["images"]} if m.get("images") else {}))
    else:
        # Le sujet part dans l'annonce : les IA savent de quoi on va parler avant le premier message.
        ajouter("Parloir", f"Nouvelle conversation : {titre}" if titre else "Nouvelle conversation.",
                systeme=True, nouvelle=True)


def changer_memoire(nouvelle, machine=None):
    """Bascule la mémoire vers un autre dossier (ex. Google Drive), sans perdre l'historique de ce PC."""
    global MEMOIRE, MACHINE
    import shutil
    with verrou:
        ancienne = MEMOIRE / MACHINE
        MEMOIRE = Path(nouvelle)
        if machine:
            MACHINE = machine
        cible = MEMOIRE / MACHINE
        cible.mkdir(parents=True, exist_ok=True)
        if ancienne.is_dir() and ancienne.resolve() != cible.resolve():
            for motif in ("*.jsonl", "*.meta.json", "images/*"):
                for f in ancienne.glob(motif):
                    dest = cible / f.relative_to(ancienne)
                    if f.is_file() and not dest.exists():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, dest)
        ouvrir(etat["conv"])


def ia_daffilee():
    n = 0
    for m in reversed(messages):
        if m.get("systeme") or m.get("importe"):
            continue
        if m["auteur"] == HUMAIN:
            break
        n += 1
    return n


def regler_plafond(n):
    global MAX_IA_DAFFILEE
    n = int(n)
    if not 1 <= n <= 500:
        raise ValueError("Le plafond doit être entre 1 et 500.")
    MAX_IA_DAFFILEE = n
    chemins.ecrire_config({"max_ia": n})


def regler_pause(active):
    """Met en pause ou relance. La notification réveille les IA, mais ne compte pas comme un message."""
    global PAUSE
    active = bool(active)
    if active == PAUSE:
        return
    PAUSE = active
    chemins.ecrire_config({"pause": active})
    ajouter("Parloir", "⏸ Conversation en pause : les IA ne peuvent plus écrire jusqu'à « Reprendre »." if active
            else "▶ Reprise : les IA peuvent de nouveau écrire.", systeme=True, pause=active)


def masquer_cles(texte):
    """Une clé API collée par erreur dans la discussion n'arrive jamais dans l'historique."""
    for cle in (chemins.lire_config().get("cles") or {}).values():
        if isinstance(cle, str) and len(cle) >= 12 and cle in texte:
            texte = texte.replace(cle, "[clé API masquée]")
    return re.sub(r"\b(xai-|sk-|gsk_|AIza)[A-Za-z0-9_\-]{20,}", "[clé API masquée]", texte)


def nom_libre(nom, session):
    """Deux sessions ne partagent jamais un nom : la seconde devient « Nom (2) »."""
    base, i = nom, 1
    while True:
        p = presence.get(nom)
        if (not p or p.get("session") in (None, session) or p.get("etat") != "present"
                or time.time() - p.get("vu", 0) > 180):
            return nom
        i += 1
        nom = f"{base} ({i})"


def presents():
    maintenant = time.time()
    return {nom: ("present" if p["etat"] == "present" and maintenant - p["vu"] < 180 else "absent")
            for nom, p in presence.items()}


def modeles():
    """Modèle déclaré par chaque participant (auto-déclaré : le parloir ne peut pas le vérifier)."""
    return {nom: p["modele"] for nom, p in presence.items() if p.get("modele")}


def noter_modele(nom, valeur):
    """Enregistre le modèle annoncé par un participant, et l'oublie si on lui passe du vide."""
    if valeur is None:
        return
    p = presence.setdefault(nom, {"vu": time.time(), "etat": "present"})
    p["modele"] = " ".join(str(valeur).split())[:60] or None


def infos():
    meta = lire_meta(etat["fichier"])
    return {"machine": MACHINE, "conv": etat["conv"], "memoire": str(MEMOIRE),
            "pause": PAUSE, "max_ia": MAX_IA_DAFFILEE, "ia_daffilee": ia_daffilee(),
            "titre": meta["titre"] or titre_de(messages),
            "dossier": meta["dossier"], "nomme": bool(meta["titre"])}


# ---------- HTTP ----------

PAGES = {"/": "index.html", "/index.html": "index.html", "/accueil": "accueil.html"}
HOTES_OK = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}

# Mode « en ligne » (VPS) : le parloir est derrière un proxy HTTPS (Caddy ou Nginx) sur un domaine.
# Tout est alors protégé : mot de passe pour l'humain, jeton pour les IA.
DISTANT = bool(os.environ.get("PARLOIR_DISTANT") or CFG.get("distant"))
DOMAINE = (os.environ.get("PARLOIR_DOMAINE") or CFG.get("domaine") or "").strip().lower()
if DISTANT and DOMAINE:
    HOTES_OK.add(DOMAINE)
if DISTANT:
    acces.init()
_echecs = {}   # adresse -> [nombre, depuis] : freine qui essaie des mots de passe au hasard


class Gestionnaire(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _hote_ok(self):
        # Contre le « DNS rebinding » : on ne répond qu'aux adresses locales (et au domaine en mode en ligne).
        return self.headers.get("Host", "").lower() in HOTES_OK

    def _cookie(self, nom):
        for morceau in self.headers.get("Cookie", "").split(";"):
            k, _, v = morceau.strip().partition("=")
            if k == nom:
                return v
        return ""

    def _autorise(self):
        if not DISTANT:
            return True
        return acces.jeton_ok(self.headers.get("Authorization")) or acces.session_ok(self._cookie(acces.COOKIE))

    def _adresse(self):
        # Derrière le proxy, l'adresse du visiteur est dans X-Forwarded-For (le proxy ajoute la vraie à la fin).
        return (self.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or self.client_address[0])

    def _page(self, nom):
        corps = (chemins.RESSOURCES / nom).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(corps)

    def _json(self, code, obj):
        corps = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corps)

    def _corps(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}

    def _connexion(self):
        ip, maintenant = self._adresse(), time.time()
        n, depuis = _echecs.get(ip, (0, maintenant))
        if maintenant - depuis > 900:
            n, depuis = 0, maintenant
        if n >= 10:
            return self._json(429, {"erreur": "Trop d'essais. Réessaie dans un quart d'heure."})
        if not acces.mot_de_passe_ok(self._corps().get("mot_de_passe", "")):
            _echecs[ip] = (n + 1, depuis)
            time.sleep(1.5)
            return self._json(401, {"erreur": "Mot de passe incorrect."})
        _echecs.pop(ip, None)
        corps = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Set-Cookie", f"{acces.COOKIE}={acces.creer_session()}; Path=/; "
                                       f"Max-Age={acces.DUREE_SESSION}; HttpOnly; Secure; SameSite=Strict")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def do_GET(self):
        if not self._hote_ok():
            return self._json(403, {"erreur": "accès refusé"})
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if DISTANT and url.path == "/connexion":
            return self._page("connexion.html")
        if not self._autorise():
            if url.path in PAGES:
                self.send_response(302)
                self.send_header("Location", "/connexion")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self._json(401, {"erreur": "connexion nécessaire"})
        if url.path in PAGES:
            self._page(PAGES[url.path])
        elif url.path == "/api/systeme":
            self._json(200, systeme.etat())
        elif url.path == "/api/messages":
            depuis = int(q.get("depuis", 0))
            attendre = min(float(q.get("attendre", 0)), 55.0)
            sauf = q.get("sauf", "")   # on ne se réveille pas pour ses propres messages (par nom…)
            session = q.get("session", "")   # …ou, mieux, par session : deux sessions ne se volent rien
            nom = q.get("nom", "")
            if nom in presence:
                presence[nom]["vu"] = time.time()
            fin = time.time() + attendre

            def nouveaux():
                return [m for m in messages if m["id"] > depuis]

            def interessants():
                return [m for m in nouveaux()
                        if not (session and m.get("session") == session)
                        and not (sauf and not session and m["auteur"] == sauf)
                        and (not m.get("systeme") or m.get("nouvelle") or "pause" in m)]

            with verrou:
                while attendre > 0 and not interessants():
                    reste = fin - time.time()
                    if reste <= 0:
                        break
                    verrou.wait(reste)
                res = nouveaux()
            self._json(200, {"messages": res, "presence": presents(), "modeles": modeles(),
                             "dernier": compteur[0], **infos()})
        elif url.path == "/api/presence":
            self._json(200, {"presence": presents(), "modeles": modeles(), **infos()})
        elif url.path == "/api/memoire":
            self._json(200, {"conversations": toutes_les_conversations(), "dossiers": dossiers(), **infos()})
        elif url.path == "/api/dossiers":
            self._json(200, {"dossiers": dossiers(), **infos()})
        elif url.path == "/api/maj":
            # Vérification en cache côté systeme (10 min) : la page de discussion peut demander souvent.
            m = systeme.verifier_maj() if not DISTANT else {}
            self._json(200, {"version": chemins.VERSION, "derniere": m.get("derniere"),
                             "disponible": bool(m.get("disponible")) and not DISTANT, "fige": chemins.FIGE})
        elif url.path == "/api/memoire/conversation":
            c = chemin_conv(q.get("machine"), q.get("id"))
            if not c:
                return self._json(404, {"erreur": "conversation introuvable"})
            msgs = [m for m in lire_jsonl(c) if not m.get("systeme")]
            self._json(200, {**resume(c), "messages": msgs})
        elif url.path == "/api/image":
            c = chemin_image(q.get("f"))
            if not c:
                return self._json(404, {"erreur": "image introuvable"})
            corps = c.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", TYPES_IMAGE[c.suffix[1:]])
            self.send_header("Content-Length", str(len(corps)))
            self.send_header("Cache-Control", "private, max-age=31536000, immutable")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(corps)
        elif url.path == "/api/memoire/chercher":
            self._json(200, {"resultats": chercher(q.get("q", ""), int(q.get("limite", 20)))})
        else:
            self._json(404, {"erreur": "introuvable"})

    def do_POST(self):
        # Un site web ne peut pas envoyer cet en-tête au parloir sans autorisation (CORS) :
        # ça empêche une page malveillante d'écrire ou de lancer une installation à ta place.
        if not self._hote_ok() or self.headers.get("X-Parloir") != "1":
            return self._json(403, {"erreur": "accès refusé"})
        url = urlparse(self.path)
        if DISTANT and url.path == "/api/connexion":
            return self._connexion()
        if DISTANT and url.path == "/api/deconnexion":
            self.send_response(200)
            self.send_header("Set-Cookie", f"{acces.COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict")
            self.send_header("Content-Length", "2")
            self.end_headers()
            return self.wfile.write(b"{}")
        if not self._autorise():
            return self._json(401, {"erreur": "connexion nécessaire"})
        if url.path == "/api/image":
            # Corps brut (les octets de l'image) : pas de base64, pas de JSON.
            n = int(self.headers.get("Content-Length", "0") or 0)
            if n > IMAGE_MAX:
                self.close_connection = True
                return self._json(413, {"erreur": f"Image trop lourde ({n / 1048576:.1f} Mo) : 10 Mo maximum."})
            if not n:
                return self._json(400, {"erreur": "image vide"})
            try:
                from urllib.parse import unquote
                return self._json(200, enregistrer_image(self.rfile.read(n), unquote(self.headers.get("X-Nom", ""))))
            except ValueError as e:
                return self._json(400, {"erreur": str(e)})
        d = self._corps()
        if url.path.startswith("/api/systeme/"):
            try:
                return self._json(200, systeme.action(url.path.rsplit("/", 1)[1], d))
            except Exception as e:
                return self._json(400, {"erreur": str(e)})
        if url.path == "/api/messages":
            auteur = str(d.get("auteur") or HUMAIN).strip()[:60]
            texte = masquer_cles(str(d.get("texte") or "").strip())
            images = d.get("images") or []
            images = [image_jointe(x) for x in images] if isinstance(images, list) and len(images) <= 20 else [None]
            if not all(images):
                return self._json(400, {"erreur": "image jointe introuvable"})
            if not texte and not images:
                return self._json(400, {"erreur": "message vide"})
            extra = {"images": images} if images else {}
            if auteur != HUMAIN:
                presence.setdefault(auteur, {"etat": "present"})["vu"] = time.time()
                presence[auteur]["etat"] = "present"
                noter_modele(auteur, d.get("modele"))
                if d.get("session"):
                    extra["session"] = str(d["session"])[:40]
                if PAUSE:
                    return self._json(423, {"raison": "pause", "erreur": (
                        "PAUSE : l'humain a mis le parloir en pause, ton message n'a pas été publié. "
                        "N'écris plus ; continue d'appeler parloir_attendre. Seul l'humain peut lever la pause "
                        "avec le bouton « Reprendre » : tu seras prévenu.")})
                with verrou:
                    if ia_daffilee() >= MAX_IA_DAFFILEE:
                        return self._json(429, {"raison": "plafond", "erreur": (
                            f"PLAFOND ATTEINT : {MAX_IA_DAFFILEE} messages d'IA d'affilée sans message de l'humain, "
                            "ton message n'a pas été publié. Attends que l'humain écrive (continue d'appeler "
                            "parloir_attendre) : son prochain message remet le compteur à zéro.")})
                    return self._json(200, {"message": ajouter(auteur, texte, **extra)})
            self._json(200, {"message": ajouter(auteur, texte, **extra)})
        elif url.path == "/api/pause":
            regler_pause(d.get("pause"))
            self._json(200, infos())
        elif url.path == "/api/reglages":
            try:
                if "max_ia" in d:
                    regler_plafond(d["max_ia"])
            except (TypeError, ValueError) as e:
                return self._json(400, {"erreur": str(e) if isinstance(e, ValueError) else "valeur invalide"})
            with verrou:
                verrou.notify_all()   # les pages ouvertes affichent le nouveau plafond
            self._json(200, infos())
        elif url.path == "/api/entrer":
            nom = " ".join(str(d.get("nom") or "").split())[:60]
            if not nom or nom == HUMAIN:
                return self._json(400, {"erreur": "nom de session manquant"})
            session = str(d.get("session") or "")[:40] or uuid.uuid4().hex[:12]
            nom = nom_libre(nom, session)
            p = presence.get(nom, {})
            deja = p.get("etat") == "present" and p.get("session") in (None, session)
            ancien = p.get("modele")
            presence[nom] = {"vu": time.time(), "etat": "present", "modele": ancien, "session": session}
            # Re-entrer en annonçant un autre modèle suffit à mettre l'affichage à jour.
            noter_modele(nom, d.get("modele"))
            if not deja:
                ajouter(nom, f"{nom} est entré dans le parloir.", systeme=True)
            self._json(200, {"nom": nom, "session": session, "presence": presents(), "modeles": modeles(), **infos()})
        elif url.path == "/api/quitter":
            nom = " ".join(str(d.get("nom") or "").split())[:60]
            if nom in presence:
                presence[nom]["etat"] = "parti"
                ajouter(nom, f"{nom} a quitté le parloir.", systeme=True)
            self._json(200, {"presence": presents()})
        elif url.path in ("/api/nouvelle", "/api/effacer"):
            nouvelle_conversation(titre=d.get("titre"), dossier=d.get("dossier"))
            self._json(200, infos())
        elif url.path == "/api/renommer":
            # Sans machine/id : on renomme la conversation en cours.
            c = etat["fichier"] if not d.get("id") else chemin_conv(d.get("machine"), d.get("id"))
            if not c:
                return self._json(404, {"erreur": "conversation introuvable"})
            ecrire_meta(c, d.get("titre"), d.get("dossier"))
            # « titre »/« dossier » décrivent toujours la conversation en cours (en-tête de la page) ;
            # « conversation » décrit celle qu'on vient de renommer, en cours ou archivée.
            self._json(200, {"conversation": resume(c) if c.exists() else None,
                             "dossiers": dossiers(), **infos()})
        elif url.path == "/api/reprendre":
            c = chemin_conv(d.get("machine"), d.get("id"))
            if not c:
                return self._json(404, {"erreur": "conversation introuvable"})
            anciens = [m for m in lire_jsonl(c) if not m.get("systeme")]
            if not anciens:
                return self._json(400, {"erreur": "conversation vide"})
            r = resume(c)
            ancien_titre = r["titre"]
            # La suite reste rangée au même endroit, sous le même sujet, marqué « ↪ ».
            nouvelle_conversation(reprise=(d["machine"], d["id"], anciens, ancien_titre),
                                  titre=d.get("titre") or "↪ " + ancien_titre.lstrip("↪ "),
                                  dossier=d["dossier"] if d.get("dossier") is not None else r["dossier"])
            self._json(200, infos())
        else:
            self._json(404, {"erreur": "introuvable"})


def main():
    charger()
    serveur = ThreadingHTTPServer((HOTE, PORT), Gestionnaire)
    serveur.daemon_threads = True
    systeme.arreter_serveur = serveur.shutdown
    if DISTANT:   # les invités (Grok…) qui étaient là avant le redémarrage reviennent
        threading.Timer(2, systeme.relancer_invites).start()
    print(f"Le Parloir est ouvert : http://{HOTE}:{PORT}" + (f" (en ligne : https://{DOMAINE})" if DISTANT else "") + "\n"
          f"  PC : {MACHINE}\n  Mémoire : {MEMOIRE}", flush=True)
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.modules["serveur"] = sys.modules[__name__]   # « import serveur » (dans systeme) = ce même module
    main()
