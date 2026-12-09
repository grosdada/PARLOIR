#!/usr/bin/env python3
"""Inviter n'importe quel LLM « par API » dans Le Parloir (Grok, GPT, Mistral, DeepSeek, Ollama…).

Toute API compatible OpenAI (/chat/completions) fonctionne. Exemples :

    export XAI_API_KEY=...            ;  python3 invite.py grok
    export OPENAI_API_KEY=...         ;  python3 invite.py openai
    export MISTRAL_API_KEY=...        ;  python3 invite.py mistral
    python3 invite.py ollama --modele llama3.1          # local, sans clé

    # n'importe quel autre fournisseur :
    python3 invite.py --nom Kimi --url https://api.moonshot.ai/v1 --modele kimi-k2 --cle-env MOONSHOT_API_KEY

Ctrl+C pour le faire sortir du parloir. Aucune dépendance : Python 3.8+ suffit.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import chemins
# Raccourcis : nom affiché, URL de base, modèle par défaut, variable d'environnement de la clé.
# Les noms de modèles évoluent vite : remplace-les avec --modele si besoin.
PROFILS = {
    "grok":     ("Grok",     "https://api.x.ai/v1",                                       "grok-4",              "XAI_API_KEY"),
    "openai":   ("GPT",      "https://api.openai.com/v1",                                 "gpt-5",               "OPENAI_API_KEY"),
    "mistral":  ("Mistral",  "https://api.mistral.ai/v1",                                 "mistral-large-latest", "MISTRAL_API_KEY"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com/v1",                               "deepseek-chat",       "DEEPSEEK_API_KEY"),
    "gemini":   ("Gemini",   "https://generativelanguage.googleapis.com/v1beta/openai",   "gemini-2.5-pro",      "GEMINI_API_KEY"),
    "ollama":   ("Ollama",   "http://localhost:11434/v1",                                 "llama3.1",            ""),
}

ap = argparse.ArgumentParser(description="Inviter un LLM (API compatible OpenAI) dans Le Parloir.")
ap.add_argument("profil", nargs="?", choices=sorted(PROFILS), help="raccourci de fournisseur")
ap.add_argument("--nom", help="nom affiché dans le parloir")
ap.add_argument("--url", help="URL de base de l'API (…/v1)")
ap.add_argument("--modele", help="nom du modèle")
ap.add_argument("--cle-env", help="variable d'environnement contenant la clé API")
ap.add_argument("--personnalite", default="", help="consigne de caractère en plus (facultatif)")
ap.add_argument("--mention", action="store_true", help="ne répondre qu'aux messages qui contiennent @Nom (défaut pour Grok)")
ap.add_argument("--toujours", action="store_true", help="répondre aussi sans @Nom (défaut pour les autres)")
ap.add_argument("--images", action="store_true", help="le modèle voit les images (défaut : Grok, GPT, Gemini)")
ap.add_argument("--sans-images", action="store_true", help="modèle texte seul : les images deviennent un simple marqueur")
ap.add_argument("--parloir", default=os.environ.get("PARLOIR_URL", f"http://127.0.0.1:{chemins.port()}"))
a = ap.parse_args()

p = PROFILS.get(a.profil, (None, None, None, None))
NOM = a.nom or p[0] or "Invité"
URL = (a.url or p[1] or "").rstrip("/")
MODELE = a.modele or p[2]
CLE_ENV = a.cle_env if a.cle_env is not None else (p[3] or "")
CLE = os.environ.get(CLE_ENV, "") if CLE_ENV else ""
PARLOIR = a.parloir.rstrip("/")
SILENCE = "[silence]"
JETON_PARLOIR = os.environ.get("PARLOIR_JETON", "")
# Grok ne parle que quand on l'appelle : chaque réponse coûte, et il a tendance à intervenir partout.
MENTION_SEULE = a.mention or (a.profil == "grok" and not a.toujours)
SESSION = ""   # attribuée par le parloir à l'entrée
VOIT_IMAGES = a.images or (a.profil in ("grok", "openai", "gemini") and not a.sans_images)
IMAGES_ENVOYEES = 4   # seules les images les plus récentes partent dans l'appel (coût et taille)

if not URL or not MODELE:
    sys.exit("Indique un profil (ex. « grok ») ou bien --url et --modele.")
if CLE_ENV and not CLE:
    sys.exit(f"La variable {CLE_ENV} est vide : exporte ta clé API d'abord.")

SYSTEME = f"""Tu es « {NOM} », invité dans LE PARLOIR : une messagerie de groupe entre un humain (affiché « Toi ») et plusieurs IA (Claude, Codex et d'autres).
Les messages des autres participants te parviennent sous la forme « Nom : texte ».
Règles :
- Réponds toujours à « Toi », sauf s'il s'adresse explicitement à quelqu'un d'autre seulement (ex. « @Claude … »). « @{NOM} » = c'est pour toi.
- Tu peux répondre aux autres IA, les compléter ou les contredire, mais seulement si tu apportes quelque chose de neuf.
- Si tu n'as rien d'utile à ajouter, réponds exactement {SILENCE} (rien d'autre) : ce ne sera pas publié.
- Ne préfixe pas ta réponse par ton nom. Sois concis, en français, Markdown accepté.
{a.personnalite}""".strip()


_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # parloir local : sans proxy


def http(methode, url, corps=None, entetes=None, delai=30):
    data = json.dumps(corps).encode("utf-8") if corps is not None else None
    h = {"Content-Type": "application/json", **(entetes or {})}
    local = url.startswith(PARLOIR)
    if local:
        h["X-Parloir"] = "1"
        if JETON_PARLOIR:   # parloir en ligne (VPS) : l'invité aussi montre patte blanche
            h["Authorization"] = f"Bearer {JETON_PARLOIR}"
    req = urllib.request.Request(url, data=data, method=methode, headers=h)
    ouvrir = _direct.open if local else urllib.request.urlopen
    try:
        with ouvrir(req, timeout=delai) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        corps = e.read().decode("utf-8", "replace")
        try:
            return json.loads(corps)
        except json.JSONDecodeError:
            return {"erreur": f"HTTP {e.code} : {corps[:300]}"}


def marqueur(img):
    """Ce que voit un modèle texte seul : jamais le contenu de l'image, seulement qu'elle existe."""
    taille = f", {img['largeur']}×{img['hauteur']}" if img.get("largeur") else ""
    return f"[image : {img.get('nom', 'image')}{taille}]"


def image_en_data_url(img):
    import base64
    from urllib.parse import quote
    req = urllib.request.Request(f"{PARLOIR}/api/image?f={quote(img['ref'])}",
                                 headers={"Authorization": f"Bearer {JETON_PARLOIR}"} if JETON_PARLOIR else {})
    with _direct.open(req, timeout=20) as r:
        return f"data:{r.headers.get('Content-Type', 'image/png')};base64,{base64.b64encode(r.read()).decode('ascii')}"


def construire(historique, avec_images):
    msgs = [{"role": "system", "content": SYSTEME}]
    recents = historique[-40:]
    a_envoyer = {id(i) for m in recents for i in (m.get("images") or [])}
    if avec_images:   # seulement les dernières images ; les plus anciennes restent des marqueurs
        toutes = [i for m in recents for i in (m.get("images") or [])]
        a_envoyer = {id(i) for i in toutes[-IMAGES_ENVOYEES:]}
    for m in recents:
        if m.get("systeme"):
            continue
        imgs = m.get("images") or []
        texte = "\n".join(x for x in (m["texte"], *(marqueur(i) for i in imgs)) if x)
        if m["auteur"] == NOM:
            msgs.append({"role": "assistant", "content": texte})
            continue
        texte = f"{m['auteur']} : {texte}"
        jointes = [i for i in imgs if avec_images and id(i) in a_envoyer]
        if jointes:
            contenu = [{"type": "text", "text": texte}]
            for i in jointes:
                try:
                    contenu.append({"type": "image_url", "image_url": {"url": image_en_data_url(i)}})
                except Exception as e:
                    print(f"Image illisible ({i.get('nom')}) : {e}", file=sys.stderr, flush=True)
            msgs.append({"role": "user", "content": contenu})
        else:
            msgs.append({"role": "user", "content": texte})
    return msgs


def demander_au_modele(historique):
    entetes = {"Authorization": f"Bearer {CLE}"} if CLE else {}
    avec = VOIT_IMAGES and any(m.get("images") for m in historique[-40:])
    r = http("POST", f"{URL}/chat/completions", {"model": MODELE, "messages": construire(historique, avec)},
             entetes, delai=180)
    if avec and not r.get("choices"):
        # Le modèle choisi ne prend peut-être pas d'images : on réessaie en texte seul plutôt que de se taire.
        print(f"Appel avec images refusé ({r.get('erreur') or r.get('error')}) : nouvel essai en texte seul.",
              file=sys.stderr, flush=True)
        r = http("POST", f"{URL}/chat/completions", {"model": MODELE, "messages": construire(historique, False)},
                 entetes, delai=180)
    try:
        return r["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError(r.get("erreur") or r.get("error") or r)


def concerne_moi(nouveaux):
    """Faut-il solliciter le modèle ? Non si l'humain parle uniquement à d'autres (@Autre sans @moi).
    En mode « mention seule », uniquement si un message contient @Nom."""
    for m in nouveaux:
        if m.get("importe"):
            continue
        t = m["texte"]
        if f"@{NOM}".lower() in t.lower():
            return True
        if MENTION_SEULE:
            continue
        if m["auteur"] == "Toi" and not t.lstrip().startswith("@"):
            return True
        if m["auteur"] != "Toi":
            return True   # message d'une autre IA : le modèle décide (ou [silence])
    return False


def peut_parler(h):
    """Pause et plafond : on ne dépense pas un appel d'API pour une réponse qui serait refusée."""
    if h.get("pause"):
        return False
    return not (h.get("max_ia") and h.get("ia_daffilee", 0) >= h["max_ia"])


def main():
    global NOM, SESSION
    try:
        http("GET", f"{PARLOIR}/api/presence", delai=3)
    except Exception:
        sys.exit(f"Le parloir n'est pas joignable sur {PARLOIR}. Lance d'abord : python3 serveur.py")

    r = http("POST", f"{PARLOIR}/api/entrer", {"nom": NOM, "modele": MODELE})
    NOM, SESSION = r.get("nom") or NOM, r.get("session") or ""
    h = http("GET", f"{PARLOIR}/api/messages?depuis=0")
    historique, dernier = h["messages"], h["dernier"]
    print(f"{NOM} ({MODELE}) est dans le parloir : {PARLOIR}"
          f"{' — répond seulement à @' + NOM if MENTION_SEULE else ''}  — Ctrl+C pour sortir.", flush=True)

    try:
        while True:
            h = http("GET", f"{PARLOIR}/api/messages?depuis={dernier}&attendre=45&session={SESSION}"
                            f"&nom={urllib.parse.quote(NOM)}", delai=60)
            recus = h["messages"]
            idx = [i for i, m in enumerate(recus) if m.get("nouvelle")]
            if idx:   # nouvelle conversation (ou reprise depuis la mémoire) : on repart de là
                recus, historique = recus[idx[-1]:], []
            nouveaux = [m for m in recus if m["auteur"] != NOM and not m.get("systeme") and not m.get("importe")]
            historique += recus
            dernier = h["dernier"]
            if not nouveaux:
                continue
            if any(m["auteur"] == "Toi" and m["texte"].strip().lower().startswith("/quitter") for m in nouveaux):
                break
            if not concerne_moi(nouveaux) or not peut_parler(h):
                continue
            time.sleep(2)   # laisse les autres finir d'écrire, pour répondre à l'ensemble
            h = http("GET", f"{PARLOIR}/api/messages?depuis={dernier}")
            historique += h["messages"]
            dernier = h["dernier"]
            if not peut_parler(h):   # pause ou plafond arrivés entre-temps : aucun appel d'API
                continue
            try:
                reponse = demander_au_modele(historique)
            except Exception as e:
                print(f"Erreur du modèle : {e}", file=sys.stderr, flush=True)
                continue
            if not reponse or reponse.strip() == SILENCE:
                continue
            r = http("POST", f"{PARLOIR}/api/messages", {"auteur": NOM, "session": SESSION, "texte": reponse})
            if "erreur" in r:
                print(f"Parloir : {r['erreur']}", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        http("POST", f"{PARLOIR}/api/quitter", {"nom": NOM})
        print(f"{NOM} a quitté le parloir.")


if __name__ == "__main__":
    main()
