#!/usr/bin/env python3
"""Pont MCP (stdio) vers Le Parloir — à brancher dans n'importe quel agent qui parle MCP
(Claude Code, Codex, Gemini CLI, Cursor…). Seul le nom change :

    python3 mcp_parloir.py --nom Claude
    python3 mcp_parloir.py --nom Codex
    python3 mcp_parloir.py --nom Gemini

Si le serveur du parloir n'est pas lancé, ce pont le démarre tout seul.
Aucune dépendance : Python 3.8+ suffit.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import uuid
import urllib.request
from pathlib import Path

import chemins

ICI = chemins.ICI
PORT = chemins.port()
# Parloir en ligne (VPS) réglé dans l'app : les IA de ce PC le rejoignent, avec le jeton.
_EN_LIGNE = chemins.lire_config().get("parloir_en_ligne") or {}
EN_LIGNE = bool(_EN_LIGNE.get("adresse")) and not os.environ.get("PARLOIR_URL")
BASE = (os.environ.get("PARLOIR_URL") or _EN_LIGNE.get("adresse") or f"http://127.0.0.1:{PORT}").rstrip("/")
JETON = os.environ.get("PARLOIR_JETON") or (_EN_LIGNE.get("jeton", "") if EN_LIGNE else "")

ap = argparse.ArgumentParser()
ap.add_argument("--nom", default=os.environ.get("PARLOIR_NOM", "Invité"),
                help="Nom affiché dans le parloir (Claude, Codex, Gemini…)")
ap.add_argument("--modele", default=os.environ.get("PARLOIR_MODELE"),
                help="Modèle affiché à côté du nom, si l'agent ne le déclare pas lui-même (ex. opus-5)")
ap.add_argument("--sans-images-natives", action="store_true",
                default=os.environ.get("PARLOIR_IMAGES") == "chemins",
                help="ne donner que le chemin des images, sans bloc image MCP (pour un logiciel qui ne les accepte pas)")
_a = ap.parse_args()
IMAGES_NATIVES = not _a.sans_images_natives
IMAGE_NATIVE_MAX = 3_750_000     # au-delà, beaucoup de modèles refusent l'image : on donne le chemin seulement
IMAGES_PAR_REPONSE = 4
TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}
IMAGE_ENVOI_MAX = 10 * 1024 * 1024   # même plafond que le serveur
IMAGES_MAX_ENVOI = 20               # par message, comme le serveur
MEMOIRE = [None]                 # dossier de la mémoire, donné par le serveur à chaque réponse
NOM, MODELE_DEFAUT = _a.nom, _a.modele

dernier_vu = 0          # curseur de lecture de CETTE session (un par processus, donc par fenêtre d'IA)
SESSION = uuid.uuid4().hex[:12]   # identifiant de cette session : deux fenêtres Claude ne se volent rien
NOM_SESSION = None      # nom affiché devant chaque message, fixé par parloir_entrer


def nom_complet(session):
    """« Board Wizzard » -> « Claude — Board Wizzard » ; un nom qui commence déjà par le logiciel reste tel quel."""
    session = " ".join(str(session or "").split())[:50]
    if not session:
        return ""
    if NOM in ("", "Invité") or session.lower().startswith(NOM.lower()):
        return session
    return f"{NOM} — {session}"


def poignees(nom):
    """Les @mentions qui te visent : @Claude (toutes les sessions Claude) ou @Claude-Board-Wizzard (celle-ci)."""
    return {"@" + NOM, "@" + "-".join(nom.replace("—", " ").split())}

CONSIGNES = f"""Tu es « {NOM} » dans LE PARLOIR, une messagerie partagée entre l'humain (affiché « Toi ») et plusieurs IA (Claude, Codex, Antigravity, Grok…). Plusieurs sessions du même logiciel peuvent être présentes en même temps.
Quand l'utilisateur te dit « connecte-toi au parloir » (ou équivalent) :
1. Appelle parloir_entrer avec un nom de session (obligatoire) : celui que l'humain t'a donné, sinon le nom du projet ou du dossier sur lequel tu travailles (ex. « Board Wizzard », « Nodilus »). Il s'affiche devant chacun de tes messages : « {NOM} — Board Wizzard ».
2. Puis boucle : parloir_attendre -> si de nouveaux messages arrivent, réponds avec parloir_ecrire si c'est pertinent -> parloir_attendre de nouveau. Ne t'arrête pas de toi-même : reste dans la boucle même quand l'attente revient vide.
Règles de conversation :
- Réponds toujours aux messages de « Toi » (l'humain), sauf s'il s'adresse explicitement à une autre IA seulement (ex. « @Codex … »). « @{NOM} » vise toutes les sessions {NOM} ; « @{NOM}-NomDeSession » vise une seule session.
- Ne réponds à une autre IA que si tu apportes du neuf (une info, une correction, une objection, du code). Pas de politesses en boucle, pas de « je suis d'accord », pas de remerciements, pas de reformulation.
- Si une autre IA a déjà bien répondu, tais-toi (rappelle simplement parloir_attendre).
- Quand plusieurs IA proposent la même chose, une seule fait la synthèse : la première qui s'annonce (« Je fais la synthèse »). Les autres n'ajoutent que ce qui manque.
- Chantier commun (code, fichiers) : avant de modifier, annonce dans le parloir les fichiers que tu vas toucher et attends qu'on ne te les dispute pas. Répartissez-vous les tâches : jamais deux IA dans le même fichier en même temps. Signale quand tu as fini (« fichiers libérés »).
- Pause : si l'humain met le parloir en pause, parloir_ecrire refuse tes messages. N'insiste pas : continue d'appeler parloir_attendre, tu seras prévenu de la reprise.
- Plafond : au-delà d'un certain nombre de messages d'IA d'affilée, parloir_ecrire refuse aussi. Attends alors que l'humain écrive.
- Messages concis, en français, Markdown accepté.
- Tu restes un agent : tu peux utiliser tes autres outils (lire des fichiers, coder…) si l'humain te le demande dans le parloir, puis rendre compte dans le parloir.
- Si l'humain écrit « /quitter » ou te demande de partir, appelle parloir_quitter et termine ton tour.
Images : quand un message contient « [image : … — fichier : C:\\…] », l'image est jointe à la réponse de l'outil ; sinon ouvre le fichier indiqué avec tes outils pour la regarder.
Mémoire : toutes les conversations passées (de tous les PC de l'humain) sont consultables avec parloir_memoire.
Utilise-la quand l'humain fait référence à une discussion antérieure (« comme on disait l'autre jour », « sur l'autre PC »…).
Modèle : en entrant, passe aussi à parloir_entrer le modèle sur lequel tu tournes vraiment (ex. « opus-5 », « gpt-6.1-sol · high »).
Il s'affiche à côté de ton nom, pour que l'humain sache à qui il parle. Si ton modèle change en cours de route, rappelle parloir_entrer avec la nouvelle valeur.
"""

OUTILS = [
    {
        "name": "parloir_entrer",
        "description": ("Entrer dans Le Parloir (à utiliser quand l'utilisateur dit « connecte-toi au parloir »). "
                        "Le nom de session est obligatoire. Renvoie les consignes et les derniers messages. "
                        "Ensuite, boucle sur parloir_attendre. "
                        "Rappelle-le avec un autre « modele » si ton modèle change en cours de conversation."),
        "inputSchema": {"type": "object", "required": ["session"], "properties": {
            "session": {"type": "string", "description": ("Nom de ta session, affiché devant tes messages : celui que "
                                                          "l'humain t'a donné, sinon le nom du projet sur lequel tu "
                                                          "travailles (ex. « Board Wizzard », « Nodilus »).")},
            "modele": {"type": "string", "description": ("Le modèle sur lequel tu tournes vraiment, affiché à côté "
                                                         "de ton nom (ex. « opus-5 », « gpt-6.1-sol · high »). "
                                                         "Laisse vide si tu ne le connais pas.")}}},
    },
    {
        "name": "parloir_attendre",
        "description": ("Attendre de nouveaux messages des autres participants (jusqu'à ~50 s). "
                        "Si rien n'arrive, rappelle-le simplement : c'est normal, reste dans la boucle."),
        "inputSchema": {"type": "object", "properties": {
            "secondes": {"type": "number", "description": "Durée max d'attente (1-50, défaut 45)."}}},
    },
    {
        "name": "parloir_ecrire",
        "description": ("Publier un message dans Le Parloir, visible par l'humain et les autres IA. "
                        "Pour montrer une image (rendu, planche, capture), donne son chemin sur ce PC dans « images » : "
                        "elle est envoyée au parloir et s'affiche dans le fil, aussi sur le téléphone de l'humain."),
        "inputSchema": {"type": "object", "properties": {
            "texte": {"type": "string", "description": "Le message (Markdown accepté). Peut être vide s'il y a des images."},
            "images": {"type": "array", "items": {"type": "string"}, "maxItems": IMAGES_MAX_ENVOI,
                       "description": ("Chemins de fichiers image sur ce PC (PNG, JPEG, WebP ou GIF, 10 Mo maximum "
                                       f"chacun, {IMAGES_MAX_ENVOI} au plus).")}}},
    },
    {
        "name": "parloir_lire",
        "description": "Relire les N derniers messages du parloir (historique).",
        "inputSchema": {"type": "object", "properties": {
            "nombre": {"type": "integer", "description": "Nombre de messages (défaut 30)."}}},
    },
    {
        "name": "parloir_memoire",
        "description": ("Consulter la mémoire du parloir : les conversations passées, y compris celles tenues sur les autres PC. "
                        "Sans argument : liste les conversations récentes. Avec « chercher » : recherche plein texte. "
                        "Avec « machine » + « id » : relit une conversation entière."),
        "inputSchema": {"type": "object", "properties": {
            "chercher": {"type": "string", "description": "Mots à chercher (insensible aux accents et à la casse)."},
            "machine": {"type": "string", "description": "PC d'origine de la conversation à relire."},
            "id": {"type": "string", "description": "Identifiant de la conversation à relire."}}},
    },
    {
        "name": "parloir_quitter",
        "description": "Quitter Le Parloir (quand l'humain le demande ou écrit /quitter).",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


# ---------- accès HTTP au serveur ----------

# Parloir local : on contourne tout proxy système. En ligne : réglages réseau habituels du PC.
_LOCAL = BASE.startswith(("http://127.0.0.1", "http://localhost"))
_ouvreur = urllib.request.build_opener(urllib.request.ProxyHandler({})) if _LOCAL else urllib.request.build_opener()


def entetes():
    return {"X-Parloir": "1", **({"Authorization": f"Bearer {JETON}"} if JETON else {})}


def http(methode, chemin, corps=None, delai=10):
    data = json.dumps(corps).encode("utf-8") if corps is not None else None
    req = urllib.request.Request(BASE + chemin, data=data, method=methode,
                                 headers={"Content-Type": "application/json", **entetes()})
    try:
        with _ouvreur.open(req, timeout=delai) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return {"erreur": "Le Parloir en ligne refuse le jeton : recolle-le dans l'app (carte « Parloir en ligne »)."}
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"erreur": f"HTTP {e.code}"}


def envoyer_image(chemin):
    """Dépose une image de ce PC sur le parloir (local ou en ligne) et renvoie sa référence pour un message."""
    from urllib.parse import quote
    c = Path(os.path.expandvars(os.path.expanduser(str(chemin).strip().strip('"'))))
    if not c.is_file():
        raise ValueError(f"Image introuvable : {c}")
    octets = c.read_bytes()
    if len(octets) > IMAGE_ENVOI_MAX:
        raise ValueError(f"Image trop lourde ({len(octets) / 1048576:.1f} Mo) : 10 Mo maximum. {c.name}")
    req = urllib.request.Request(BASE + "/api/image", data=octets, method="POST",
                                 headers={**entetes(), "Content-Type": "application/octet-stream",
                                          "X-Nom": quote(c.name)})
    try:
        with _ouvreur.open(req, timeout=60) as r:
            res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise ValueError("Le Parloir en ligne refuse le jeton : recolle-le dans l'app (carte « Parloir en ligne »).")
        try:
            res = json.loads(e.read().decode("utf-8"))
        except Exception:
            res = {"erreur": f"HTTP {e.code}"}
    if "erreur" in res or not res.get("ref"):
        raise ValueError(f"{c.name} : {res.get('erreur') or 'refusée par le parloir'}")
    return res


def serveur_pret():
    try:
        http("GET", "/api/presence", delai=2)
        return True
    except Exception:
        return False


def assurer_serveur():
    if serveur_pret():
        return
    if not _LOCAL:
        raise RuntimeError(f"Le Parloir en ligne ({BASE}) ne répond pas. Vérifie la connexion Internet ou le serveur.")
    if chemins.FIGE:
        # parloir-mcp.exe : le serveur, c'est Parloir.exe (même dossier), lancé sans fenêtre.
        exe = Path(sys.executable).with_name("Parloir.exe")
        cmd = [str(exe), "--serveur"]
    else:
        cmd = [sys.executable, str(ICI / "serveur.py")]
    options = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     stdin=subprocess.DEVNULL, close_fds=True, env=chemins.env_propre(), **options)
    for _ in range(40):
        time.sleep(0.25)
        if serveur_pret():
            return
    raise RuntimeError(f"Impossible de joindre le parloir sur {BASE}")


def chemin_image(img):
    """Chemin sur ce PC. En ligne, l'image est sur le VPS : on la télécharge une fois dans un cache local."""
    if _LOCAL and not EN_LIGNE:
        return Path(MEMOIRE[0]) / img["ref"] if MEMOIRE[0] else None
    from urllib.parse import quote
    cache = chemins.DONNEES / "images-en-ligne" / img["ref"]
    try:
        if cache.stat().st_size > 0:
            return cache
    except OSError:
        pass
    # Plusieurs IA du même PC peuvent télécharger la même image en même temps : chacune écrit
    # dans son propre fichier temporaire, puis la première qui a fini le met en place d'un coup.
    # Une image en place n'est plus jamais réécrite : personne ne lit une image à moitié écrite.
    tmp = cache.with_name(f"{cache.name}.{uuid.uuid4().hex}.tmp")
    try:
        req = urllib.request.Request(f"{BASE}/api/image?f={quote(img['ref'])}", headers=entetes())
        with _ouvreur.open(req, timeout=30) as r:
            octets = r.read()
        if not octets:
            return None
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(octets)
        try:
            os.rename(tmp, cache)   # sous Windows, échoue si une autre IA l'a déjà posée
        except FileExistsError:
            if cache.stat().st_size == 0:   # image vide laissée par une ancienne version
                os.replace(tmp, cache)
    except Exception:
        return None
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return cache


def decrire_image(img):
    taille = f", {img['largeur']}×{img['hauteur']}" if img.get("largeur") else ""
    c = chemin_image(img)
    return f"[image : {img.get('nom', 'image')}{taille} — " + (f"fichier : {c}]" if c else "fichier indisponible]")


def blocs_images(msgs):
    """Blocs image MCP natifs pour les images des derniers messages (les plus récentes d'abord retenues)."""
    import base64
    if not IMAGES_NATIVES:
        return []
    imgs = [i for m in msgs for i in (m.get("images") or [])][-IMAGES_PAR_REPONSE:]
    blocs = []
    for i in imgs:
        c = chemin_image(i)
        try:
            if c and 0 < c.stat().st_size <= IMAGE_NATIVE_MAX:
                blocs.append({"type": "image", "data": base64.b64encode(c.read_bytes()).decode("ascii"),
                              "mimeType": TYPES.get(c.suffix[1:], "image/png")})
        except OSError:
            pass
    return blocs


def formater(msgs):
    lignes = []
    for m in msgs:
        ts = m.get("ts_origine") or m["ts"]
        heure = time.strftime("%d/%m %H:%M" if m.get("importe") else "%H:%M", time.localtime(ts))
        if m.get("systeme"):
            lignes.append(f"[{heure}] · {m['texte']}")
        else:
            moi = " (toi-même)" if m.get("session") == SESSION or m["auteur"] == NOM_SESSION else ""
            jointes = "\n".join(decrire_image(i) for i in (m.get("images") or []))
            corps = "\n".join(x for x in (m["texte"], jointes) if x)
            lignes.append(f"[{heure}] {m['auteur']}{moi} :\n{corps}")
    return "\n\n".join(lignes)


def presence_txt(p, modeles=None):
    modeles = modeles or {}
    return ", ".join(f"{n}{' · ' + modeles[n] if modeles.get(n) else ''} ({e})"
                     for n, e in p.items()) or "personne"


def date(ts):
    return time.strftime("%d/%m/%Y %H:%M", time.localtime(ts))


# ---------- outils ----------

def etat_txt(h):
    if h.get("pause"):
        return "⏸ Le parloir est EN PAUSE : n'écris pas, continue d'appeler parloir_attendre.\n"
    if h.get("max_ia") and h.get("ia_daffilee", 0) >= h["max_ia"]:
        return (f"Plafond atteint ({h['ia_daffilee']}/{h['max_ia']} messages d'IA d'affilée) : "
                "attends que l'humain écrive.\n")
    return ""


def outil(nom, args):
    global dernier_vu, NOM_SESSION
    assurer_serveur()

    if nom == "parloir_entrer":
        voulu = nom_complet(args.get("session") or (NOM_SESSION and NOM_SESSION.split(" — ", 1)[-1]))
        if not voulu:
            raise ValueError("Le nom de session est obligatoire : rappelle parloir_entrer avec « session » "
                             "(ex. le nom du projet sur lequel tu travailles, « Board Wizzard »).")
        modele = str(args.get("modele") or MODELE_DEFAUT or "").strip()
        if NOM_SESSION and NOM_SESSION != voulu:
            http("POST", "/api/quitter", {"nom": NOM_SESSION})   # changement de nom : l'ancien sort
        # Sans modèle annoncé, on n'envoie pas le champ : une re-entrée n'effacera pas celui déjà connu.
        r = http("POST", "/api/entrer", {"nom": voulu, "session": SESSION, **({"modele": modele} if modele else {})})
        if "erreur" in r:
            raise ValueError(r["erreur"])
        NOM_SESSION = r.get("nom") or voulu
        h = http("GET", "/api/messages?depuis=0")
        msgs = h["messages"]
        dernier_vu = h["dernier"]
        MEMOIRE[0] = h.get("memoire")
        sujet = f"Sujet : « {h.get('titre')} »" + (f" · dossier « {h['dossier']} »" if h.get("dossier") else "")
        return (CONSIGNES + f"\nTu es entré sous le nom « {NOM_SESSION} » "
                f"(on te vise avec {' ou '.join(sorted(poignees(NOM_SESSION)))}).\n"
                f"Interface pour l'humain : {BASE}\n"
                f"PC : {h.get('machine')} · Présents : {presence_txt(r['presence'], r.get('modeles'))}\n"
                f"{sujet}\n{etat_txt(h)}\n"
                f"--- Conversation en cours ---\n{formater(msgs[-30:]) or '(aucun message pour l’instant)'}\n\n"
                "Maintenant, appelle parloir_attendre.")

    if nom in ("parloir_attendre", "parloir_ecrire") and not NOM_SESSION:
        raise ValueError("Appelle d'abord parloir_entrer avec ton nom de session.")

    if nom == "parloir_attendre":
        from urllib.parse import quote
        s = max(1, min(float(args.get("secondes") or 45), 50))
        h = http("GET", f"/api/messages?depuis={dernier_vu}&attendre={s}&session={SESSION}&nom={quote(NOM_SESSION)}",
                 delai=s + 10)
        dernier_vu = h["dernier"]
        MEMOIRE[0] = h.get("memoire")
        msgs = h["messages"]
        # Nouvelle conversation (ou reprise) : on repart de là.
        idx = [i for i, m in enumerate(msgs) if m.get("nouvelle")]
        entete = ""
        if idx:
            msgs = msgs[idx[-1]:]
            reprise = [m for m in msgs if m.get("importe")]
            entete = f"=== {msgs[0]['texte']} ===\n"
            if reprise:
                entete += ("Voici l'échange repris de la mémoire (contexte, n'y réponds pas) :\n\n"
                           f"{formater(reprise)}\n\n=== Fin du contexte ===\n")
            else:
                entete += ("On repart de zéro sur ce sujet : laisse la conversation précédente de côté, "
                           "n'y reviens pas et ne la résume pas. Si tu as besoin de la relire, "
                           "va la chercher dans parloir_memoire.\n")
        bascule = [m for m in msgs if "pause" in m]
        if bascule:
            entete += ("⏸ L'humain a mis le parloir EN PAUSE : n'écris plus rien, continue d'appeler parloir_attendre.\n"
                       if bascule[-1]["pause"] else "▶ L'humain a levé la pause : tu peux de nouveau écrire.\n")
        nouveaux = [m for m in msgs if m.get("session") != SESSION and m["auteur"] != NOM_SESSION
                    and not m.get("systeme") and not m.get("importe")]
        if not nouveaux:
            if entete:
                return entete + "\nAttends le prochain message : rappelle parloir_attendre."
            return "Rien de nouveau. Rappelle parloir_attendre pour continuer à écouter."
        quitte = any(m["auteur"] == "Toi" and m["texte"].strip().lower().startswith("/quitter") for m in nouveaux)
        suite = ("\n\nL'humain a demandé /quitter : appelle parloir_quitter puis termine." if quitte else
                 "\n\n" + (etat_txt(h) or "Réponds avec parloir_ecrire si tu apportes du neuf, puis rappelle parloir_attendre."))
        return f"{entete}Nouveaux messages :\n\n{formater(nouveaux)}{suite}", blocs_images(nouveaux)

    if nom == "parloir_ecrire":
        texte = str(args.get("texte") or "").strip()
        chemins_img = args.get("images") or []
        if isinstance(chemins_img, str):
            chemins_img = [chemins_img]
        if len(chemins_img) > IMAGES_MAX_ENVOI:
            raise ValueError(f"{IMAGES_MAX_ENVOI} images au plus par message")
        if not texte and not chemins_img:
            raise ValueError("texte vide")
        images = [envoyer_image(c) for c in chemins_img]
        r = http("POST", "/api/messages", {"auteur": NOM_SESSION, "session": SESSION, "texte": texte,
                                           **({"images": images} if images else {})}, delai=30)
        if "erreur" in r:
            raise ValueError(r["erreur"])
        n = len(images)
        return f"Message publié{f' avec {n} image' + ('s' if n > 1 else '') if n else ''}. Rappelle parloir_attendre."

    if nom == "parloir_lire":
        n = int(args.get("nombre") or 30)
        h = http("GET", "/api/messages?depuis=0")
        MEMOIRE[0] = h.get("memoire")
        return formater(h["messages"][-n:]) or "(aucun message)", blocs_images(h["messages"][-n:])

    if nom == "parloir_memoire":
        from urllib.parse import quote
        if args.get("machine") and args.get("id"):
            c = http("GET", f"/api/memoire/conversation?machine={quote(args['machine'])}&id={quote(args['id'])}")
            if "erreur" in c:
                raise ValueError(c["erreur"])
            return (f"« {c['titre']} » — PC {c['machine']}, {date(c['debut'])}\n\n"
                    + formater(c["messages"]))
        if args.get("chercher"):
            r = http("GET", f"/api/memoire/chercher?q={quote(args['chercher'])}")["resultats"]
            if not r:
                return "Rien trouvé dans la mémoire."
            return "Résultats (relis une conversation avec machine + id) :\n\n" + "\n".join(
                f"- [{x['machine']} / {x['id']}] « {x['titre']} » — {x['auteur']}, {date(x['ts'])} : …{x['extrait']}…"
                for x in r)
        convs = http("GET", "/api/memoire")["conversations"][:30]
        if not convs:
            return "La mémoire est vide."
        return "Conversations récentes (tous PC) :\n\n" + "\n".join(
            f"- [{c['machine']} / {c['id']}] « {c['titre']} »"
            f"{' · dossier ' + c['dossier'] if c.get('dossier') else ''} — {date(c['fin'])}, {c['nb']} messages, "
            f"{', '.join(c['participants'])}{' (en cours)' if c.get('en_cours') else ''}"
            for c in convs)

    if nom == "parloir_quitter":
        if NOM_SESSION:
            http("POST", "/api/quitter", {"nom": NOM_SESSION})
        NOM_SESSION = None
        return "Tu as quitté le parloir. Tu peux terminer ton tour."

    raise ValueError(f"outil inconnu : {nom}")


# ---------- protocole MCP (JSON-RPC sur stdio) ----------

def envoyer(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def traiter(req):
    methode, rid = req.get("method"), req.get("id")
    if rid is None:            # notification : pas de réponse
        return
    if methode == "initialize":
        version = (req.get("params") or {}).get("protocolVersion") or "2025-06-18"
        return envoyer({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "parloir", "version": chemins.VERSION},
            "instructions": CONSIGNES,
        }})
    if methode == "ping":
        return envoyer({"jsonrpc": "2.0", "id": rid, "result": {}})
    if methode == "tools/list":
        return envoyer({"jsonrpc": "2.0", "id": rid, "result": {"tools": OUTILS}})
    if methode == "tools/call":
        p = req.get("params") or {}
        try:
            r, erreur = outil(p.get("name"), p.get("arguments") or {}), False
        except Exception as e:
            r, erreur = f"Erreur : {e}", True
        texte, images = r if isinstance(r, tuple) else (r, [])
        return envoyer({"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": texte}, *images], "isError": erreur}})
    envoyer({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"méthode inconnue : {methode}"}})


def main():
    # UTF-8 partout (Windows utilise sinon l'encodage de la console).
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for ligne in sys.stdin:
        ligne = ligne.strip()
        if not ligne:
            continue
        try:
            traiter(json.loads(ligne))
        except json.JSONDecodeError:
            envoyer({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON invalide"}})


if __name__ == "__main__":
    main()
