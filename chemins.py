"""Où se trouvent les fichiers du Parloir, en mode script (git clone) ou en mode application (Parloir.exe)."""
import json
import os
import sys
from pathlib import Path

FIGE = getattr(sys, "frozen", False)          # True quand on tourne depuis Parloir.exe
WINDOWS = os.name == "nt"
ICI = Path(__file__).resolve().parent

# Fichiers embarqués (index.html, accueil.html, parloir-mcp.exe…)
RESSOURCES = Path(getattr(sys, "_MEIPASS", ICI))

if FIGE and WINDOWS:
    # Données de l'utilisateur : %APPDATA%\Parloir ; programme installé : %LOCALAPPDATA%\Programs\Parloir
    DONNEES = Path(os.environ.get("APPDATA", Path.home())) / "Parloir"
    INSTALL = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / "Parloir"
else:
    DONNEES = Path(os.environ.get("PARLOIR_DONNEES", ICI))
    INSTALL = ICI

CONFIG = DONNEES / "config.json"

try:   # écrit par la fabrication de l'exe (GitHub Actions) à partir du numéro de version
    VERSION = (RESSOURCES / "version.txt").read_text(encoding="utf-8").strip().lstrip("v")
except OSError:
    VERSION = "0.0.0-dev"


def lire_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def ecrire_config(modifs):
    cfg = lire_config()
    cfg.update(modifs)
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg


def port():
    return int(os.environ.get("PARLOIR_PORT") or lire_config().get("port") or 7777)


def env_propre(base=None):
    """Environnement pour lancer un autre programme depuis Parloir.exe ou parloir-mcp.exe.

    Un exe PyInstaller « onefile » transmet à ses enfants le chemin de son dossier temporaire
    (_MEIxxxx). Si l'enfant est lui aussi un exe PyInstaller, il réutilise ce dossier… qui disparaît
    quand le parent se ferme (« Failed to load Python DLL »). On efface donc ces traces.
    """
    e = dict(os.environ if base is None else base)
    for k in list(e):
        if k.startswith("_PYI_") or k in ("_MEIPASS2", "_PYI_ARCHIVE_FILE"):
            del e[k]
    e["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    for k in ("TCL_LIBRARY", "TK_LIBRARY", "SSL_CERT_FILE") if FIGE else ():
        v = e.get(k, "")
        if v and "_MEI" in v:
            del e[k]
    return e
