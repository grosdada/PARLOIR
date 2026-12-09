#!/usr/bin/env bash
# Le Parloir en ligne — installation (ou mise à jour) sur un VPS Ubuntu.
#
#   curl -fsSL https://raw.githubusercontent.com/grosdada/PARLOIR/main/installation/vps.sh -o parloir-vps.sh
#   sudo bash parloir-vps.sh parloir.mondomaine.fr
#
# Relancer la même commande plus tard met le Parloir à jour, sans toucher aux conversations ni aux réglages.
# Ce que fait le script :
#   - installe Python et Git s'ils manquent, télécharge le Parloir dans /opt/parloir ;
#   - range les données dans /var/lib/parloir (conversations, images, réglages, mot de passe) ;
#   - lance le Parloir comme service (il redémarre tout seul, même après un redémarrage du VPS) ;
#   - le publie en HTTPS sur ton domaine : avec Nginx s'il est déjà là, sinon avec Caddy.
set -euo pipefail
cd /

DEPOT="https://github.com/grosdada/PARLOIR.git"
CODE=/opt/parloir
DONNEES=/var/lib/parloir
PORT=7777

dire()   { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()     { printf '  \033[32m✓\033[0m %s\n' "$*"; }
alerte() { printf '  \033[33m!\033[0m %s\n' "$*"; }
stop()   { printf '\n\033[31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || stop "Lance ce script avec sudo : sudo bash $0 ton.domaine.fr"
grep -qi ubuntu /etc/os-release 2>/dev/null || alerte "Ce n'est pas Ubuntu : ça devrait marcher, mais ce n'est pas testé."

DOMAINE="${1:-}"
if [ -z "$DOMAINE" ] && [ -f "$DONNEES/config.json" ]; then
  DOMAINE=$(python3 -c "import json;print(json.load(open('$DONNEES/config.json')).get('domaine',''))" 2>/dev/null || true)
fi
if [ -z "$DOMAINE" ]; then
  read -r -p "Adresse du Parloir (ex. parloir.mondomaine.fr) : " DOMAINE </dev/tty
fi
DOMAINE=$(printf '%s' "$DOMAINE" | tr 'A-Z' 'a-z' | sed -E 's#^https?://##; s#/.*$##')
printf '%s' "$DOMAINE" | grep -Eq '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$' \
  || stop "« $DOMAINE » n'est pas un nom de domaine valide."

dire "1/6  Outils de base"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 git curl ca-certificates gnupg >/dev/null
ok "Python $(python3 -c 'import sys;print(".".join(map(str,sys.version_info[:2])))'), Git"

dire "2/6  Le domaine pointe-t-il vers ce serveur ?"
IP_ICI=$(curl -4 -fsS --max-time 8 https://ifconfig.me 2>/dev/null || hostname -I | awk '{print $1}')
IP_DNS=$(getent ahostsv4 "$DOMAINE" 2>/dev/null | awk 'NR==1{print $1}' || true)
if [ -n "$IP_DNS" ] && [ "$IP_DNS" = "$IP_ICI" ]; then
  ok "$DOMAINE → $IP_ICI"
else
  alerte "$DOMAINE pointe vers « ${IP_DNS:-rien} », ce serveur est $IP_ICI."
  alerte "Chez Hostinger : Domaines → $DOMAINE → DNS → ajoute un enregistrement A « ${DOMAINE%%.*} » vers $IP_ICI."
  alerte "J'installe quand même : le HTTPS se mettra en place tout seul dès que le domaine pointera ici."
fi

dire "3/6  Le Parloir"
id parloir >/dev/null 2>&1 || useradd --system --home "$DONNEES" --shell /usr/sbin/nologin parloir
if [ -d "$CODE/.git" ]; then
  git -C "$CODE" fetch -q --tags origin main && git -C "$CODE" reset -q --hard origin/main
  ok "Mis à jour"
else
  git clone -q "$DEPOT" "$CODE"
  ok "Téléchargé dans $CODE"
fi
git -C "$CODE" fetch -q --tags origin || true
(git -C "$CODE" describe --tags --abbrev=0 2>/dev/null || echo v0.0.0) | sed 's/^v//' > "$CODE/version.txt"
mkdir -p "$DONNEES"
chown -R parloir:parloir "$DONNEES"
chmod 700 "$DONNEES"
sudo -u parloir PARLOIR_DONNEES="$DONNEES" python3 - "$DOMAINE" "$PORT" <<'PY'
import sys
sys.path.insert(0, "/opt/parloir")
import chemins
cfg = chemins.lire_config()
chemins.ecrire_config({"distant": True, "domaine": sys.argv[1], "hote": "127.0.0.1", "port": int(sys.argv[2]),
                       "machine": cfg.get("machine") or "VPS"})
PY
ACCES=$(cd "$CODE" && sudo -u parloir PARLOIR_DONNEES="$DONNEES" python3 acces.py init)
MOT_DE_PASSE=$(printf '%s\n' "$ACCES" | sed -n 's/^MOT_DE_PASSE=//p')
JETON=$(printf '%s\n' "$ACCES" | sed -n 's/^JETON=//p')
chmod 600 "$DONNEES/config.json"
ok "Réglages dans $DONNEES (version $(cat "$CODE/version.txt"))"

dire "4/6  Service (démarre tout seul)"
cat > /etc/systemd/system/parloir.service <<EOF
[Unit]
Description=Le Parloir
After=network-online.target
Wants=network-online.target

[Service]
User=parloir
Group=parloir
WorkingDirectory=$CODE
Environment=PARLOIR_DONNEES=$DONNEES
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $CODE/serveur.py
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DONNEES

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable -q parloir
systemctl restart parloir
for _ in $(seq 1 20); do
  curl -fs -o /dev/null -H "Host: $DOMAINE" "http://127.0.0.1:$PORT/connexion" && break
  sleep 0.5
done
curl -fs -o /dev/null -H "Host: $DOMAINE" "http://127.0.0.1:$PORT/connexion" \
  || stop "Le Parloir ne démarre pas. Journal : journalctl -u parloir -n 50"
ok "Le Parloir tourne (journal : journalctl -u parloir -f)"

dire "5/6  HTTPS sur $DOMAINE"
port_pris() { ss -ltnH "( sport = :$1 )" 2>/dev/null | grep -q .; }
if systemctl is-active -q nginx 2>/dev/null; then
  cat > /etc/nginx/sites-available/parloir <<EOF
server {
    listen 80;
    server_name $DOMAINE;
    client_max_body_size 12m;
    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_buffering off;
        proxy_read_timeout 120s;
    }
}
EOF
  ln -sf /etc/nginx/sites-available/parloir /etc/nginx/sites-enabled/parloir
  nginx -t -q && systemctl reload nginx
  apt-get install -y -qq certbot python3-certbot-nginx >/dev/null
  if certbot --nginx -d "$DOMAINE" --non-interactive --agree-tos --register-unsafely-without-email --redirect -q; then
    ok "Nginx + certificat Let's Encrypt"
  else
    alerte "Certificat pas encore obtenu (le domaine pointe-t-il ici ?). Relance ce script une fois le DNS à jour."
  fi
elif systemctl is-active -q apache2 2>/dev/null; then
  stop "Apache occupe déjà le serveur web : ce cas n'est pas encore géré par le script. Le Parloir tourne en local (port $PORT) ; demande à Claude d'ajouter Apache."
elif ! command -v caddy >/dev/null && { port_pris 80 || port_pris 443; }; then
  stop "Un autre programme occupe le port 80 ou 443 ($(ss -ltnpH '( sport = :80 or sport = :443 )' | head -1)). Le Parloir tourne en local (port $PORT)."
else
  if ! command -v caddy >/dev/null; then
    apt-get install -y -qq debian-keyring debian-archive-keyring apt-transport-https >/dev/null
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq && apt-get install -y -qq caddy >/dev/null
  fi
  F=/etc/caddy/Caddyfile
  BLOC="# --- Le Parloir (début) ---
$DOMAINE {
	request_body {
		max_size 12MB
	}
	reverse_proxy 127.0.0.1:$PORT {
		flush_interval -1
	}
}
# --- Le Parloir (fin) ---"
  if [ -f "$F" ] && grep -q '^# --- Le Parloir (début) ---' "$F"; then
    sed -i '/^# --- Le Parloir (début) ---/,/^# --- Le Parloir (fin) ---/d' "$F"
  elif [ -f "$F" ] && ! grep -vE '^\s*(#|$)' "$F" | grep -vqE '^\s*(:80|root|file_server|\{|\})'; then
    : > "$F"   # Caddyfile d'origine (page d'exemple) : on la remplace
  fi
  printf '%s\n' "$BLOC" >> "$F"
  caddy fmt --overwrite "$F" >/dev/null 2>&1 || true
  caddy validate --config "$F" --adapter caddyfile >/dev/null 2>&1 || stop "Configuration Caddy invalide : $F"
  systemctl enable -q caddy
  systemctl reload caddy 2>/dev/null || systemctl restart caddy
  ok "Caddy (certificat HTTPS automatique)"
fi
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
  ok "Pare-feu : ports 80 et 443 ouverts"
fi

dire "6/6  Vérification"
EN_LIGNE=non
for _ in $(seq 1 30); do
  if curl -fs -o /dev/null --max-time 5 "https://$DOMAINE/connexion"; then EN_LIGNE=oui; break; fi
  sleep 3
done
if [ "$EN_LIGNE" = oui ]; then
  ok "https://$DOMAINE répond"
else
  alerte "https://$DOMAINE ne répond pas encore. Causes possibles : le domaine ne pointe pas encore ici,"
  alerte "ou le pare-feu Hostinger (hPanel → VPS → Pare-feu) bloque les ports 80 et 443."
fi

printf '\n\033[1m════════════════════════════════════════════════════════════\033[0m\n'
printf '  Le Parloir en ligne : \033[1mhttps://%s\033[0m\n' "$DOMAINE"
if [ -n "$MOT_DE_PASSE" ]; then
  printf '  Mot de passe        : \033[1m%s\033[0m   (note-le !)\n' "$MOT_DE_PASSE"
else
  printf '  Mot de passe        : inchangé\n'
fi
printf '  Jeton des IA        : %s\n' "$JETON"
printf '\n  Sur chaque PC : app Le Parloir → carte « Parloir en ligne » → colle l'"'"'adresse et le jeton.\n'
printf '  Changer le mot de passe : sudo -u parloir PARLOIR_DONNEES=%s python3 %s/acces.py motdepasse\n' "$DONNEES" "$CODE"
printf '  Mettre à jour plus tard : relance cette même commande.\n'
printf '\033[1m════════════════════════════════════════════════════════════\033[0m\n'
