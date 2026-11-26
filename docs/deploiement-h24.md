# Faire tourner le bot H24 sans laisser le PC allume

Le bot est pret a tourner en continu, mais l'execution MetaTrader 5 impose une
contrainte : **le module Python `MetaTrader5` n'existe que sous Windows** (c'est
une DLL qui dialogue avec le terminal par IPC local). Il faut donc un hote
Windows, ou Linux + Wine.

Cinq options, de la plus propre a la plus bricolee. Si l'objectif est
**Render.com**, lire directement l'**option E** : Render est sous Linux et ne
peut pas executer MT5 ; il faut passer par l'API REST OANDA v20.

---

## Option A - VPS Windows payant (~5 a 10 EUR/mois) : la plus fiable

C'est ce que je recommande si le budget le permet. Aucune surprise, aucune
couche de compatibilite.

1. Prendre un VPS Windows Server 2022, 2 vCPU / 2 Go RAM minimum chez OVH,
   Contabo, Hetzner (Windows non dispo chez Hetzner), Ionos, etc.
2. Se connecter en RDP.
3. Installer MetaTrader 5 EXNESS, Python 3.12, puis `pip install MetaTrader5`.
4. Copier le dossier `B_Trade` (sans `logs/` ni `reports/`).
5. Creer un compte demo par instance, ou reutiliser les comptes existants avec
   `mt5.login` + variable d'environnement `BTRADE_MT5_PASSWORD`.
6. Planificateur de taches Windows : lancer `scripts\start_bots.ps1` au
   demarrage. Le superviseur relance deja le bot apres une erreur.

Duree de mise en place : 20 minutes.

---

## Option B - Oracle Cloud Always Free + Wine (gratuit a vie)

Oracle offre en permanence une instance `VM.Standard.E2.1.Micro`
(1 vCPU AMD x86, 1 Go RAM, 50 Go disque). C'est suffisant pour MT5 + le bot,
mais l'installation de Wine est delicate.

**Points de vigilance**

- 1 Go de RAM est juste : MT5 consomme 300 a 500 Mo sous Wine.
- Il faut un serveur X virtuel (`Xvfb`) car MT5 est une application graphique.
- Le module `MetaTrader5` etant une extension Windows, il faut **Python Windows
  installe dans Wine**, pas le Python Linux.
- Les identifiants enregistres dans `accounts.dat` sont chiffres pour une
  installation donnee : sur la VM, il faudra renseigner `mt5.login` et le mot
  de passe via `BTRADE_MT5_PASSWORD`.
- Oracle peut recuperer les instances Always Free inactives : garder le bot
  actif evite ce cas, mais ce n'est pas garanti contractuellement.

**Etapes**

```bash
# 1. Base
sudo apt update
sudo dpkg --add-architecture i386
sudo apt install -y wine64 wine32 xvfb unzip cabextract python3-venv

# 2. Prefixe Wine 64 bits dedie
export WINEPREFIX=$HOME/.wine-mt5
export WINEARCH=win64
xvfb-run -a wineboot -i
xvfb-run -a winetricks -q corefonts vcrun2019   # polices + runtime VC++

# 3. Python Windows dans Wine
#    Telecharger python-3.12.7-amd64.exe puis :
xvfb-run -a wine python-3.12.7-amd64.exe /quiet InstallAllUsers=1 PrependPath=1
xvfb-run -a wine python.exe -m pip install MetaTrader5

# 4. MetaTrader 5 portable + projet
#    Copier depuis le PC : le dossier d'installation EXNESS et B_Trade
xvfb-run -a wine ~/mt5/terminal64.exe /portable &
sleep 30

# 5. Lancer le bot
cd ~/B_Trade
export BTRADE_MT5_PASSWORD='motdepasse-demo'
xvfb-run -a wine python.exe -u scripts/supervise.py configs/live_10usd.toml
```

**Service systemd** (`deploy/btrade@.service`) pour survivre aux reboots :

```ini
[Unit]
Description=B_Trade bot demo (%i)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
Environment=WINEPREFIX=/home/ubuntu/.wine-mt5
Environment=WINEARCH=win64
Environment=DISPLAY=:99
EnvironmentFile=/home/ubuntu/btrade.env
WorkingDirectory=/home/ubuntu/B_Trade
ExecStartPre=/usr/bin/Xvfb :99 -screen 0 1024x768x16
ExecStart=/usr/bin/wine python.exe -u scripts/supervise.py configs/live_%i.toml
Restart=always
RestartSec=30
StandardOutput=append:/home/ubuntu/B_Trade/logs/bot_%i.log
StandardError=append:/home/ubuntu/B_Trade/logs/bot_%i.log

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now btrade@10usd
sudo systemctl enable --now btrade@1000usd
```

Duree de mise en place : 1 a 2 heures, avec des essais.

---

## Option C - Changer de broker pour une API HTTP (le plus propre)

Le vrai probleme vient de MT5, pas du bot. Un broker avec une API REST
(OANDA v20, IG, Saxo, Alpaca pour les actions) permet de faire tourner le bot
sur **n'importe quel Linux gratuit** (Oracle, Google Cloud e2-micro, Fly.io,
Railway), sans Wine, avec 100 Mo de RAM.

- Compte demo OANDA gratuit, API v20 documentee.
- Il faudrait ecrire un `OandaBroker` + un `OandaFeed` en respectant l'interface
  de `PaperBroker` (memes methodes `open`, `close`, `modify`, `mark`,
  `check_stops`). Compter une journee de travail.
- Avantage : plus de terminal a maintenir, plus de fenetre Windows, execution
  au tick possible, deploiement en une commande.

---

## Option D - Sans carte bancaire : execution par intermittence (GitHub Actions)

Les options A, B et C supposent toutes une inscription qui demande une carte
(verification d'identite chez Oracle, paiement chez un VPS). Sans carte, deux
constats a accepter :

1. **Aucun hebergeur gratuit ne fait tourner un terminal Windows 24 h/24 sans
   carte.** Les offres « free VPS » sont soit des essais de 7 jours, soit des
   services qui demandent une carte a l'inscription.
2. **Le bot n'a pas besoin de tourner en continu.** La strategie travaille sur
   des bougies M15 closes : un reveil **toutes les 15 minutes** suffit. Entre
   deux reveils, les positions sont protegees par leur SL/TP cote serveur.

### D1 - GitHub Actions, cron toutes les 15 min (gratuit, sans carte)

Le workflow est deja dans le depot : `.github/workflows/bot-mt5-15m.yml`.
Chaque passage lance un job Windows qui :

1. restaure (ou installe) un terminal Exness portable dans `C:\mt5`,
2. se connecte au compte demo, reactive l'algo trading, redemarre le terminal,
3. execute **un seul passage multi-agents** (`scripts/agent_once.py`, voir
   `docs/agents-cron.md`) : etat relu chez le broker, signal frais uniquement,
   limites de risque, gestion de la position (ouverture / SL / break-even /
   cloture),
4. s'arrete. La position reste chez le broker, rien a conserver localement.

**Mise en place**

1. Creer un depot **public** sur GitHub (le gratuit sans carte).
2. Depuis `C:\Projets\B_Trade` :

   ```powershell
   git init
   git add .
   git commit -m "B_Trade - bot MT5 demo"
   git branch -M main
   git remote add origin https://github.com/<compte>/<depot>.git
   git push -u origin main
   ```

3. Dans `Settings > Secrets and variables > Actions`, ajouter :

   | Secret | Exemple | Role |
   |---|---|---|
   | `MT5_SERVER` | `Exness-MT5Trial10` | serveur du compte demo |
   | `MT5_LOGIN_1000` | `486163218` | compte 1 000 USD |
   | `MT5_PASSWORD_1000` | mot de passe demo | compte 1 000 USD |
   | `MT5_LOGIN_10` | `486164348` | compte 10 USD |
   | `MT5_PASSWORD_10` | mot de passe demo | compte 10 USD |

   Les mots de passe sont ceux des comptes demo. S'ils sont inconnus, les
   reinitialiser depuis l'espace client Exness (aucune carte requise).

4. Onglet `Actions > bot-mt5-15m > Run workflow` pour un premier test manuel.
   Lire le log du job : il doit afficher le compte, la bougie traitee, puis
   `Passage termine`.

5. Ensuite le cron prend le relais toutes les 15 minutes.

Pour ne demarrer qu'avec un seul compte (par exemple si un mot de passe manque),
supprimer temporairement son entree dans la `matrix` du workflow.

**Points importants**

- Depot **public** obligatoire pour les minutes gratuites (un depot prive n'a
  que 2 000 min/mois, insuffisant pour 96 passages/jour).
- Le cron GitHub est « best effort » : il peut demarrer avec 5 a 20 min de
  retard, et il est desactive apres 60 jours sans activite du depot.
- Pas de tick a tick : on perd les entrees intrabar, ce qui est acceptable en
  M15 mais pas en scalping.
- Le premier passage installe MT5 (~2-4 min) puis le met en cache ; les
  suivants demarrent en quelques dizaines de secondes.
- Cout : 0 EUR, aucune carte.
- Le garde-fou `mt5.demo_only = true` refuse tout compte reel : le workflow ne
  peut pas envoyer d'ordre sur un compte finance, meme par erreur.

### D2 - Etudiant : Azure for Students / GitHub Student Pack (sans carte)

Si tu disposes d'une adresse scolaire, Azure for Students donne 100 USD de
credit sans carte, et le GitHub Student Developer Pack inclut des credits
DigitalOcean / Azure. Cela permet une **vraie VM Windows H24** pendant
plusieurs mois, donc MT5 sans bricolage. A verifier selon ton statut.

### D3 - Colab / Replit : backtests seulement

Gratuits et sans carte, mais les sessions sont coupees (Colab : quelques heures
au mieux) et ne peuvent pas heberger un bot de trading en continu. Utiles pour
lancer `compare_strategies.py` ou un walk-forward, pas pour le live.

---

## Option E - Render + OANDA v20 (gratuit, sans carte, service quasi H24)

C'est la reponse a la contrainte « Render » : **Render ne peut pas executer
MetaTrader 5**. Le module Python `MetaTrader5` est une DLL Windows et Render
tourne sous Linux. La solution propre est de garder le meme moteur de trading
mais de changer de source d'execution : **l'API REST OANDA v20**, qui est du
HTTP pur et fonctionne sur n'importe quel Linux.

Le code est deja en place :

- `btrade/oanda.py` : client v20, broker (ordres + SL/TP cote serveur,
  adoption de position, reconciliation des clotures SL/TP) ;
- `btrade/feeds.py` : `OandaFeed` (bougies M15 closes, la bougie en formation
  est ecartee) ;
- `configs/oanda_demo_1000usd.toml` : compte practice 1 000 USD ;
- `scripts/render_app.py` : serveur HTTP `/health` + bot dans un thread ;
- `render.yaml` : blueprint Render (plan free, un seul service).

### E1 - Creer le compte OANDA practice (aucune carte)

1. Ouvrir un compte **fxTrade Practice** sur `https://www.oanda.com`.
   Aucune carte bancaire n'est demandee pour la demo.
2. Dans l'espace client, section **Manage API Access**, generer un token
   personnel (portee « trade »). Le noter : il ne s'affiche qu'une fois.
3. Relever l'**identifiant de compte** (format `101-001-1234567-001`).

### E2 - Tester en local

```powershell
$env:OANDA_API_TOKEN = "votre-token"
$env:OANDA_ACCOUNT_ID = "101-001-1234567-001"
$env:OANDA_ENV = "practice"

python -m btrade oanda doctor -c configs/oanda_demo_1000usd.toml
python -m btrade oanda run    -c configs/oanda_demo_1000usd.toml --dry-run
```

`doctor` affiche le compte, l'instrument, le spread et les trades ouverts.
`run --dry-run` ne place aucun ordre. Pour envoyer des ordres practice :
`python -m btrade oanda run -c configs/oanda_demo_1000usd.toml --live`
(ou `oanda.dry_run = false` dans le TOML).

Le declencheur de securite reste actif : `oanda.demo_only = true` refuse
`OANDA_ENV=live`. Ne le desactivez jamais pour un test.

### E3 - Deployer sur Render

1. Pousser le depot sur GitHub (public ou prive, Render lit le depot).
2. Render > **New > Blueprint**, selectionner le depot : Render lit
   `render.yaml` et cree le service `btrade-oanda`.
3. Dans **Environment**, renseigner les deux secrets :
   - `OANDA_API_TOKEN`
   - `OANDA_ACCOUNT_ID`
   (`OANDA_ENV=practice` et `BTRADE_CONFIG` sont deja dans le blueprint.)
4. Deployer. L'URL publique ressemble a
   `https://btrade-oanda.onrender.com`.
5. Verifier `https://<service>.onrender.com/health` : le JSON doit contenir
   `"status": "ok"` et l'etat du bot (`running`, `equity`, `position`).

### E4 - Empecher la mise en veille (obligatoire en gratuit)

Render endort un service web apres **15 minutes sans requete HTTP entrante**.
Un thread Python ne suffit pas : il faut un ping externe.

- Creer un moniteur gratuit sur **UptimeRobot** ou **cron-job.org**.
- URL : `https://<service>.onrender.com/health`
- Frequence : toutes les **5 a 10 minutes** (5 min est plus sur).
- Le moniteur doit envoyer un `GET` et attendre un code 200.

Sans ce ping, le bot est coupe au bout de 15 min. Avec, il reste eveille
H24, dans la limite des 750 h/mois du plan gratuit (un seul service 24/7
tient dans le quota : 750 h ≈ 31,25 jours).

### E5 - Ce qui se passe en cas de redeploiement ou de coupure

- Les positions sont **protegees cote OANDA** par leur SL/TP : une coupure
  du service ne laisse pas de position nue.
- Au redemarrage, le broker **adopte** le trade ouvert (meme instrument) et
  reprend la gestion (trailing stop, cloture, reconciliation).
- Si plusieurs trades sont ouverts sur l'instrument, le bot refuse de
  demarrer : c'est volontaire, il ne gere qu'une position nette.
- Les rapports HTML ne sont pas conserves sur Render (disque ephemere).
  Les logs sont visibles dans **Logs** du service.

### E6 - Limites honnetes

- Render free = **un seul service** : on ne peut pas faire tourner les deux
  comptes (10 USD et 1 000 USD) en meme temps. On deploie le 1 000 USD sur
  OANDA ; le 10 USD reste sur MT5 local ou GitHub Actions si besoin.
- Le ping externe est un contournement assume du plan gratuit : si UptimeRobot
  tombe, le service s'endort.
- Le changement de broker ne change pas l'edge de la strategie. Les backtests
  restent negatifs : OANDA rend l'execution fiable, pas la strategie rentable.

---

## Ce qu'il faut retenir

| Critere | A - VPS Windows | B - Oracle + Wine | C - OANDA | D1 - GitHub Actions | E - Render + OANDA |
|---|---|---|---|---|---|
| Cout | 5-10 EUR/mois | 0 | 0 | 0 | **0** |
| Carte bancaire | oui | oui (verification) | non | non | **non** |
| Fiabilite | elevee | moyenne | elevee | moyenne | moyenne |
| Mise en place | 20 min | 1-2 h | 1 jour de dev | 2-4 h | **30 min** |
| PC allume | non | non | non | non | **non** |
| Temps reel | oui | oui | oui | non (toutes les 15 min) | **oui (poll 5 s)** |
| Maintenance | faible | moyenne | faible | moyenne | **faible** |

Tant que le bot tourne sur ce PC, il faut que la session Windows reste ouverte :
le PC en veille ou eteint coupe le bot. Les positions deja ouvertes restent
protegees par leur SL/TP cote serveur, et le bot les reprend au redemarrage
(meme `mt5.magic`).
