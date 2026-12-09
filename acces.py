#!/usr/bin/env python3
"""Accès au Parloir quand il tourne sur un serveur en ligne (VPS).

- Toi : un mot de passe, puis un cookie de session valable 90 jours.
- Les IA (parloir-mcp, invités par API) : un jeton secret, envoyé dans l'en-tête Authorization.

Sur le serveur :
    python3 acces.py init           crée le jeton et un mot de passe s'ils manquent (et les affiche)
    python3 acces.py motdepasse     choisit un nouveau mot de passe
    python3 acces.py jeton          affiche le jeton des IA
    python3 acces.py nouveau-jeton  remplace le jeton (il faudra le recoller sur chaque PC)
"""
import base64
import getpass
import hashlib
import hmac
import secrets
import sys
import time

import chemins

TOURS = 300_000
DUREE_SESSION = 90 * 24 * 3600
COOKIE = "parloir_session"


def hacher(mot_de_passe):
    sel = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", mot_de_passe.encode("utf-8"), sel, TOURS)
    return f"pbkdf2${TOURS}${base64.b64encode(sel).decode()}${base64.b64encode(h).decode()}"


def verifier(mot_de_passe, empreinte):
    try:
        _, tours, sel, h = str(empreinte).split("$")
        calcul = hashlib.pbkdf2_hmac("sha256", str(mot_de_passe).encode("utf-8"), base64.b64decode(sel), int(tours))
        return hmac.compare_digest(calcul, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


def _secret():
    return str(chemins.lire_config().get("secret") or "").encode("utf-8")


def creer_session():
    fin = int(time.time()) + DUREE_SESSION
    signature = hmac.new(_secret(), str(fin).encode(), hashlib.sha256).hexdigest()
    return f"{fin}.{signature}"


def session_ok(valeur):
    try:
        fin, signature = str(valeur).split(".", 1)
        attendu = hmac.new(_secret(), fin.encode(), hashlib.sha256).hexdigest()
        return bool(_secret()) and hmac.compare_digest(signature, attendu) and int(fin) > time.time()
    except ValueError:
        return False


def jeton_ok(entete):
    jeton = str(chemins.lire_config().get("jeton") or "")
    donne = str(entete or "")
    if donne.lower().startswith("bearer "):
        donne = donne[7:].strip()
    return bool(jeton) and hmac.compare_digest(donne.encode(), jeton.encode())


def mot_de_passe_ok(mot_de_passe):
    return verifier(mot_de_passe, chemins.lire_config().get("mot_de_passe"))


def changer_mot_de_passe(nouveau):
    if len(nouveau) < 8:
        raise ValueError("8 caractères minimum.")
    # Changer le secret déconnecte toutes les sessions ouvertes avec l'ancien mot de passe.
    chemins.ecrire_config({"mot_de_passe": hacher(nouveau), "secret": secrets.token_hex(32)})


def init():
    cfg = chemins.lire_config()
    modifs, nouveau_mdp = {}, None
    if not cfg.get("secret"):
        modifs["secret"] = secrets.token_hex(32)
    if not cfg.get("jeton"):
        modifs["jeton"] = secrets.token_urlsafe(32)
    if not cfg.get("mot_de_passe"):
        nouveau_mdp = "-".join(secrets.token_hex(3) for _ in range(3))
        modifs["mot_de_passe"] = hacher(nouveau_mdp)
    if modifs:
        chemins.ecrire_config(modifs)
    return nouveau_mdp


if __name__ == "__main__":
    ordre = sys.argv[1] if len(sys.argv) > 1 else ""
    if ordre == "init":
        mdp = init()
        if mdp:
            print(f"MOT_DE_PASSE={mdp}")
        print(f"JETON={chemins.lire_config()['jeton']}")
    elif ordre == "motdepasse":
        a = getpass.getpass("Nouveau mot de passe (8 caractères minimum) : ")
        if a != getpass.getpass("Encore une fois : "):
            sys.exit("Les deux ne sont pas identiques.")
        changer_mot_de_passe(a)
        print("Mot de passe changé. Les navigateurs déjà connectés devront se reconnecter.")
    elif ordre == "jeton":
        print(chemins.lire_config().get("jeton") or "(aucun : lance « acces.py init »)")
    elif ordre == "nouveau-jeton":
        chemins.ecrire_config({"jeton": secrets.token_urlsafe(32)})
        print("Nouveau jeton : " + chemins.lire_config()["jeton"])
        print("Recolle-le dans l'app Parloir de chaque PC (carte « Parloir en ligne »).")
    else:
        print(__doc__)
