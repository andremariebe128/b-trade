# B_Trade - bot de trading Forex en Python

Bot de trading Forex avec **backtest**, **paper trading** et **execution sur
compte demo MetaTrader 5**. Aucune dependance obligatoire : le coeur tourne
avec la bibliotheque standard Python 3.11+.

> **Avertissement** : ce projet est un outil educatif et technique. L'execution
> est volontairement limitee aux comptes de **demonstration** : un garde-fou
> refuse categoriquement tout compte reel. Les resultats sur donnees synthetiques
> n'ont aucune valeur predictive. Le trading comporte un risque de perte totale
> du capital.

---

## 1. Fonctionnalites

- Moteur evenementiel bougie par bougie, sans lookahead (execution a l'ouverture
  de la bougie suivante en backtest).
- Broker papier realiste : spread, slippage, commission, swap, levier, marge,
  stop out, stops/take profits, trailing stop.
- Dimensionnement par risque (% du capital) ou lot fixe, avec controle de marge.
- Protection drawdown maximal (kill switch).
- 6 strategies : `sma_cross`, `ema_cross`, `macd`, `donchian`, `bollinger`,
  `rsi_reversion`, avec indicateurs incrementaux maison.
- Donnees : generateur synthetique a regimes, CSV, MetaTrader 5.
- Paper trading en flux : replay CSV, marche synthetique, ou prix MT5 en temps reel.
- **Execution sur compte demo MT5** : ordres marche, SL/TP serveur, reconciliation
  des positions et des deals, retries requote/remplissage, garde-fou anti-compte-reel.
- Optimisation de parametres par recherche sur grille.
- Rapports : resume console, rapport HTML autonome (courbe d'equity, drawdown,
  trades), CSV des trades, CSV de l'equity, JSON des metriques.
- 64 tests unitaires (`unittest`, sans dependance), dont la couche MT5 avec un
  faux terminal.

---

## 2. Installation

```powershell
# Python 3.11+ (teste avec 3.14 sur Windows)
python --version

# Aucune dependance obligatoire. Pour les donnees / le temps reel MT5 :
pip install MetaTrader5

# ou
pip install -r requirements.txt
```

Optionnel (installation du package et de la commande `btrade`) :

```powershell
pip install -e .
btrade --help
```

Sans installation, utilisez `python -m btrade ...` ou `python main.py ...`.

---

## 3. Demarrage rapide

```powershell
# 1) Backtest sur donnees synthetiques (aucune config requise)
python -m btrade backtest

# 2) Rapport HTML dans reports/backtest_report.html
#    + trades CSV, equity CSV, metriques JSON

# 3) Paper trading simule (150 bougies, sans attente)
python -m btrade paper --max-bars 150 --tick-seconds 0

# 4) Generer un CSV de donnees synthetiques
python -m btrade data --bars 20000 --out data/EURUSD_H1.csv

# 5) Changer de strategie
python -m btrade backtest --strategy donchian

# 6) Optimiser les parametres (grille definie dans [optimize.grid])
python -m btrade optimize --top 10

# 7) Lister les strategies et leurs parametres
python -m btrade strategies

# 8) Afficher la configuration resolue
python -m btrade config

# 9) Diagnostic MetaTrader 5 (compte demo)
python -m btrade mt5 doctor -c configs/mt5_demo_10usd.toml

# 10) Execution demo : simulation puis ordres reels
python -m btrade mt5 run -c configs/mt5_demo_10usd.toml --dry-run
python -m btrade mt5 run -c configs/mt5_demo_10usd.toml --live

# 11) Diagnostic et execution OANDA v20 (practice, portable Linux/Render)
python -m btrade oanda doctor -c configs/oanda_demo_1000usd.toml
python -m btrade oanda run    -c configs/oanda_demo_1000usd.toml --dry-run
```

Toutes les commandes acceptent `-c/--config`, `-v/--verbose`, `-q/--quiet`, et
les surcharges `--symbol`, `--timeframe`, `--bars`, `--seed`, `--strategy`.

---

## 4. Utiliser MetaTrader 5

### 4.1 Donnees historiques

1. Installer le terminal MT5 et se connecter a un compte (demo de preference).
2. Installer le module Python : `pip install MetaTrader5`.
3. Dans `config.toml` :

```toml
[data]
provider = "mt5"
symbol = "EURUSD"       # nom exact du symbole dans MT5 (ex. "EURUSD.r", "EURUSDm")
timeframe = "H1"
bars = 20000

[mt5]
login = 12345678
password = "..."        # ou variable d'environnement BTRADE_MT5_PASSWORD
server = "Votre-Broker-Demo"
path = "C:/Program Files/MetaTrader 5/terminal64.exe"
```

Puis :

```powershell
python -m btrade backtest
```

Si le mot de passe est deja enregistre dans le terminal, laissez `login = 0` et
`password = ""` : le module reutilise la session ouverte.

> Les timestamps MT5 sont l'heure serveur du broker (souvent UTC+2/+3). Le bot
> detecte automatiquement le decalage via le tick courant et convertit tout en
> UTC. Si la detection echoue (marche ferme), fixez `mt5.server_utc_offset`
> (par exemple `2.0` ou `3.0`).

### 4.2 Paper trading sur prix reels

```toml
[data]
provider = "mt5"
symbol = "EURUSD"
timeframe = "M5"

[paper]
poll_seconds = 5
status_every = 12
max_bars = 0            # 0 = jusqu'a Ctrl+C
```

```powershell
python -m btrade paper
```

Le bot attend la cloture de chaque bougie, applique la strategie, et simule
localement les ordres (aucun ordre n'est envoye au broker). `Ctrl+C` arrete
proprement et ecrit les rapports.

### 4.3 Execution sur compte demo MT5

Le bot peut envoyer de vrais ordres, mais **uniquement sur un compte de
demonstration**. `MT5Client` verifie `account_info().trade_mode` et refuse
categoriquement tout compte reel (`mt5.demo_only = true`).

#### Preparation

1. Terminal MT5 installe et connecte a un compte **demo**.
2. Module Python installe : `pip install MetaTrader5`.
3. Dans le terminal : `Outils > Options > Expert Advisors`, cocher
   **« Autoriser le trading algorithmique »**, puis redemarrer MT5. Sans cela,
   `mt5.initialize()` renvoie `(-6, 'Terminal: Authorization failed')`.
4. Verifier la connexion :

```powershell
python -m btrade mt5 doctor -c configs/mt5_demo_10usd.toml
```

Le diagnostic affiche le terminal, le compte, le symbole resolu (par exemple
`EURUSD` -> `EURUSDm`), le spread, les modes de remplissage, le fuseau serveur
et l'etat du trading algorithmique.

#### Lancer

```powershell
# 1) Simulation : signaux et gestion du risque, AUCUN ordre envoye
python -m btrade mt5 run -c configs/mt5_demo_10usd.toml --dry-run

# 2) Ordres demo reels (SL/TP places cote serveur)
python -m btrade mt5 run -c configs/mt5_demo_10usd.toml --live

# 3) Arret limite apres 20 bougies (utile pour un premier essai)
python -m btrade mt5 run -c configs/mt5_demo_10usd.toml --live --max-bars 20

# 4) Lister les symboles du terminal
python -m btrade mt5 symbols EURUSD
```

`Ctrl+C` arrete la boucle **sans fermer la position** : elle reste protegee par
son stop loss et son take profit. Le bot la reprend au demarrage suivant si elle
porte le meme `mt5.magic`.

#### Securite

- `mt5.demo_only = true` : refuse tout compte non-demo.
- `mt5.dry_run = true` : aucun ordre par defaut ; `--live` force l'envoi.
- Une position existante sur le symbole est **adoptee** si son magic correspond,
  sinon le demarrage est refuse (compte netting : le bot fusionnerait avec elle).
- Le drawdown maximal ferme la position et arrete le trading.
- Aucun ordre n'est envoye si le spread depasse `risk.max_spread_pips`.

### 4.4 Execution sur compte demo OANDA v20

`MetaTrader5` n'existe que sous Windows. Pour tourner sur un hebergeur Linux
(Render, Railway, un VPS Linux...), B_Trade parle directement a l'**API REST
OANDA v20**. Les stops et take profits sont eux aussi places cote serveur.

1. Creer un compte **fxTrade Practice** (gratuit, sans carte).
2. Generer un token dans **Manage API Access**.
3. Renseigner les variables d'environnement (ne jamais ecrire le token dans le
   TOML) :

```powershell
$env:OANDA_API_TOKEN  = "votre-token"
$env:OANDA_ACCOUNT_ID = "101-001-1234567-001"
$env:OANDA_ENV        = "practice"
```

```powershell
python -m btrade oanda doctor -c configs/oanda_demo_1000usd.toml
python -m btrade oanda run    -c configs/oanda_demo_1000usd.toml --dry-run
```

- `oanda.demo_only = true` refuse `OANDA_ENV=live` : le bot ne peut pas trader
  un compte reel.
- Le broker **adopte** le trade ouvert au redemarrage (protection SL/TP cote
  OANDA), et refuse de demarrer si plusieurs trades traînent sur l'instrument.
- Les prix lus sont des prix `mid` (bougies closes uniquement), le spread reel
  est relu avant chaque ordre.

Pour l'hebergement H24 gratuit, voir `docs/deploiement-h24.md` (option E :
Render + OANDA, avec `render.yaml` et `scripts/render_app.py`).

#### Quel capital pour un compte demo ?

| Capital | Reglage conseille | Remarque |
|---|---|---|
| **10 USD** | `mode = "fixed"`, `fixed_lot = 0.01` | Un stop de 20 pips vaut deja ~20 % du capital. Sert uniquement a valider la plomberie (ordres, stops, reconnexion), pas la performance. |
| **1 000 USD** | `mode = "risk"`, `risk_per_trade_pct = 0.5` | 5 USD de risque par trade ; stop 25 pips -> 0.02 lot. C'est le minimum pour juger une strategie en demo. |

Avec 10 USD, le lot minimum de 0.01 rend le risque par trade structurellement
eleve : aucun sizing ne peut le corriger. Utilisez ce compte pour 1 a 2 jours de
tests techniques, puis passez au compte a 1 000 USD.

#### Limites connues

- Le bot ne gere **qu'une position nette** par symbole (comptes netting). Les
  comptes hedging ne sont pas supportes.
- Les ordres sont envoyes a la cloture de bougie (`FILL_CLOSE`), pas au tick.
- Pas de gestion des nouvelles, des sessions de marche ni des trous de liquidite.
- Le mot de passe doit rester hors du TOML : variable `BTRADE_MT5_PASSWORD`.
- Le token OANDA doit rester hors du TOML : variable `OANDA_API_TOKEN`.

---

## 5. Configuration

Le fichier `config.toml` est entierement commente. Les sections absentes
prennent leurs valeurs par defaut. Les cles inconnues declenchent un warning.

| Section | Role |
|---|---|
| `[account]` | devise, capital, levier, spread, slippage, commission, swap, taux de conversion |
| `[instrument]` | surcharges de specification (contract size, pip, digits, lots) |
| `[data]` | provider (`synthetic`, `csv`, `mt5`, `oanda`), symbole, timeframe, chemin CSV, nombre de bougies, seed |
| `[strategy]` | nom + table `[strategy.params]` |
| `[risk]` | mode de sizing, risque par trade, stop par defaut, RR, trailing, drawdown max, spread max |
| `[backtest]` | warmup, cloture en fin de donnees |
| `[report]` | dossier et exports |
| `[paper]` | bougies max, frequence de statut, polling MT5/OANDA |
| `[optimize]` | objectif, nombre minimum de trades, grille |
| `[mt5]` | terminal, identifiants, magic, suffixe de symbole, mode de remplissage, fuseau, dry-run, garde-fou demo |
| `[oanda]` | compte, token, environnement, timeout, retries, tag, dry-run, garde-fou demo |

### Exemples de configurations

- `config.toml` : configuration principale (SMA cross H1, donnees synthetiques).
- `configs/trend_donchian_h4.toml` : suivi de tendance, H4.
- `configs/mean_reversion_bollinger_m15.toml` : retour a la moyenne, M15.
- `configs/mt5_demo_10usd.toml` : execution demo MT5, capital 10 USD (test technique).
- `configs/mt5_demo_1000usd.toml` : execution demo MT5, capital 1 000 USD (validation strategie).
- `configs/oanda_demo_1000usd.toml` : execution demo OANDA v20, capital 1 000 USD (Linux/Render).

```powershell
python -m btrade backtest -c configs/trend_donchian_h4.toml
```

### Unites et conventions

- Les bougies sont des prix **BID**. Le ASK = BID + `spread_pips`.
- Long : entree au ASK + slippage ; sortie au BID - slippage.
- Short : entree au BID - slippage ; sortie au ASK + slippage.
- Stops et take profits sont evalues sur le **BID** pour les deux sens.
- `commission_per_lot` est preleve a l'ouverture.
- Le swap est applique a chaque changement de date (une fois par jour, pas de
  triple swap le mercredi).
- PnL converti vers la devise du compte : `quote == compte` -> 1 ;
  `base == compte` -> `1 / prix` ; sinon table `[account].conversion`.

---

## 6. Strategies

| Nom | Style | Parametres par defaut |
|---|---|---|
| `sma_cross` | tendance | `fast=20, slow=50, atr_period=14, atr_stop_mult=1.5` |
| `ema_cross` | tendance | `fast=12, slow=26, atr_period=14, atr_stop_mult=1.5` |
| `macd` | tendance | `fast=12, slow=26, signal=9, atr_period=14, atr_stop_mult=1.5` |
| `donchian` | cassure | `period=20, exit_period=10, atr_period=14, atr_stop_mult=2.0` |
| `bollinger` | retour a la moyenne | `period=20, num_std=2.0, atr_period=14, atr_stop_mult=2.0` |
| `rsi_reversion` | retour a la moyenne | `period=14, oversold=30, overbought=70, exit_level=50, ...` |

Si `atr_stop_mult > 0`, la strategie fournit un stop base sur l'ATR ; le take
profit est calcule par le gestionnaire de risque avec `risk_reward`.

### Ecrire une strategie

```python
from btrade.strategies.base import BarContext, Strategy
from btrade.models import Signal


class MyStrategy(Strategy):
    name = "my_strategy"
    description = "Exemple"
    default_params = {"period": 20}

    def on_bar(self, ctx: BarContext) -> Signal | None:
        close = ctx.candle.close
        # ... calcul d'indicateur ...
        target = 1 if close > 1.10 else -1
        return self._resolve(ctx, target, "ma condition")
```

`_resolve` evite les ordres inutiles : il n'emet un signal que si la cible
change, si une position doit etre (re)ouverte apres un stop, ou si le sens doit
etre inverse. Enregistrez ensuite la classe dans `btrade/strategies/registry.py`.

---

## 7. Moteur et garanties

- **Pas de lookahead** : une decision prise a la cloture de la bougie N est
  executee a l'ouverture de N+1. Les stops sont verifies avec le high/low de la
  bougie en cours. Si le prix ouvre au-dela du stop, le fill se fait a
  l'ouverture (gap), pas au niveau du stop.
- **Ordre des verifications** dans une bougie : execution du signal en attente a
  l'ouverture -> stops/TP -> trailing -> swap -> mark-to-market -> strategie ->
  drawdown.
- **Une seule position nette** a la fois. Un signal oppose ferme puis retourne.
- **Warmup** : aucun trade avant `backtest.warmup_bars`, mais les indicateurs
  sont alimentes des la premiere bougie.
- **Drawdown max** : si l'equity perd `risk.max_drawdown_pct` depuis son plus
  haut, la position est fermee et le trading s'arrete (y compris en backtest).
- **Marge** : la taille est reduite pour tenir dans la marge libre ; si le lot
  minimal ne passe pas, le trade est refuse.
- **Stop out** : si le niveau de marge tombe sous `account.stop_out_level`, la
  position est liquidee.

---

## 8. Structure du projet

```
B_Trade/
  config.toml                 configuration principale
  configs/                    variantes pretes a l'emploi
  main.py                     point d'entree alternatif
  btrade/
    cli.py                    commandes (backtest, paper, data, optimize, ...)
    config.py                 chargement TOML + validation
    models.py                 Candle, Instrument, Signal, Position, Trade
    instruments.py            specification des paires
    fx.py                     conversion vers la devise du compte
    indicators.py             SMA, EMA, RSI, ATR, Bollinger, Donchian, MACD
    strategies/               strategies + registre
    risk.py                   sizing et stops
    broker.py                 broker papier
    mt5_client.py             connexion MT5, symboles, garde-fou demo, fuseau
    mt5_broker.py             execution MT5 (ordres, SL/TP, reconciliation)
    oanda.py                  client REST v20, broker OANDA, reconciliation
    engine.py                 coeur de session (backtest, paper et live)
    backtest.py               execution d'un backtest
    paper.py                  boucle de paper trading
    live.py                   boucle de trading demo (MT5 ou OANDA)
    feeds.py                  flux replay / synthetique / MT5 / OANDA
    data.py                   CSV, generateur, MT5, OANDA
    metrics.py                statistiques de performance
    report.py                 console, HTML, CSV, JSON
    optimize.py               recherche sur grille
  scripts/
    render_app.py             serveur /health + bot OANDA (Render)
  tests/                      86 tests unitaires
  reports/                    rapports generes (ignore par git)
  data/                       donnees CSV
```

---

## 9. Tests

```powershell
python -m unittest discover -v
```

Les tests couvrent : instruments, conversion FX, sizing et marge, broker
(PnL, spread, commissions, gaps, swap), indicateurs, CSV, metriques, absence de
lookahead, warmup, kill switch drawdown, backtest de bout en bout, configuration,
rapports, et la couche MT5 (resolution de symbole, garde-fou demo, ordres,
retries de remplissage, reconciliation des deals, fuseau serveur) avec un faux
terminal injecte.

---

## 10. Pistes d'amelioration

- Support des comptes hedging et des positions multiples.
- Ordres limites / stop en attente, et execution au tick.
- Fournisseur OANDA v20 (donnees + ordres demo).
- Walk-forward analysis et Monte Carlo.
- Multi-symboles et portefeuille (correlation, exposition agregee).
- Triple swap, commissions par side, financing intraday.
- Backtest tick par tick ou M1 pour les strategies intraday.
- Interface web (FastAPI) et notifications (Telegram/e-mail).
