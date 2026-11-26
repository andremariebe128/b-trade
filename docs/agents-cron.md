# Mode multi-agents pour le cron GitHub Actions

Ce mode remplace `scripts/run_once.py` dans le workflow `bot-mt5-15m.yml`.
Il est lance par `scripts/agent_once.py` et vit dans `btrade/agents/`.

## Le probleme qu'il resout

Avec un cron, le bot demarre **a froid toutes les 15 minutes** et le cron
GitHub est instable (retards de 5 a 20 min, passages sautes). L'ancien
`run_once.py` rejouait la strategie comme en continu, ce qui posait trois
problemes :

1. **Entree au hasard** : la strategie raisonne par *etat* (« long tant que
   SMA20 > SMA50 »). Au premier passage, elle ouvrait donc une position en
   plein milieu d'une tendance, sans aucun croisement.
2. **Re-entree en boucle** : apres chaque stop ou take profit, le passage
   suivant (15 min plus tard) rouvrait aussitot une position.
3. **Aucune memoire** : pas de limite de pertes du jour, pas de repos apres
   une perte, un arret sur drawdown remis a zero a chaque passage.

## Principe : le broker est la seule memoire

Aucun fichier d'etat. A chaque passage, le **grand-livre** relit chez MT5 :
positions ouvertes, deals du jour, pertes consecutives, pic de solde et
drawdown (reconstruits depuis l'historique des deals). Un passage rate, tardif
ou rejoue ne peut donc rien casser.

## Les agents

| Agent | Question posee | Ce qu'il peut decider |
|---|---|---|
| **Marche** | Les conditions permettent-elles de trader ? | bloquer les entrees : donnees perimees, bougie « dans le futur » (fuseau serveur faux), spread, hors session, vendredi soir, marche trop calme ; imposer la cloture avant le week-end |
| **Signal** | Le signal est-il *frais* ? | n'autoriser l'entree que sur un nouveau croisement (tolere 1 passage rate) ; declencher la sortie si la position n'est plus alignee |
| **Risque** | A-t-on le droit d'ouvrir ? | bloquer : perte du jour, nb d'entrees, repos, serie de pertes, position deja ouverte, position manuelle ; **imposer la cloture** : drawdown max, duree max |
| **Execution** | Comment envoyer sans erreur ? | ordres idempotents, SL garanti, break-even, fermeture des doublons, annulation si le prix a fui |
| **Superviseur** | Dans quel ordre ? | orchestre, relance en cas d'erreur transitoire, ecrit le resume |

Ordre d'un passage : donnees -> grand-livre -> Marche -> Signal -> Risque ->
doublons -> sorties -> protection / break-even -> entree.
Les sorties passent toujours **avant** les entrees, et une sortie de securite
(drawdown, vendredi soir, duree max) ne depend jamais de la fraicheur des donnees.

## Garde-fous contre les positions « en desordre »

- **Une seule position** (`max_open_positions = 1`) ; les doublons portant notre
  magic sont fermes, les positions d'un autre magic (ouverture manuelle) bloquent
  toute entree au lieu de faire planter le passage.
- **Idempotence** : le commentaire de l'ordre contient l'horodatage de la bougie
  (`bt2611231545 L ...`). Une bougie deja executee n'est jamais rejouee, meme si
  la position a ete fermee entre-temps.
- **Pas de poursuite du prix** : si le cron arrive en retard et que le prix a
  fui de plus de `max_entry_drift_stop_fraction` x stop prevu, l'entree est annulee.
- **Repos** : 45 min apres une cloture, 120 min apres une perte ; pause jusqu'au
  lendemain apres 3 pertes de suite ; 3 entrees maximum par jour (UTC).
- **Stop toujours present** : une position sans SL en recoit un ; si le prix l'a
  deja depasse, ou si le broker refuse de le poser, elle est fermee et le job
  passe en erreur (tu recois l'e-mail GitHub).
- **Un croisement = une seule entree** : l'empreinte porte sur la bougie du
  croisement, pas sur la derniere bougie. Meme « frais » pendant 2 passages, un
  croisement stoppe n'est pas repris.
- **Inversion de strategie** : apres la cloture, le grand-livre est relu et les
  limites du jour sont re-evaluees avant d'ouvrir dans l'autre sens (sans le
  temps de repos, la sortie etant voulue).
- **Historique incomplet** : si une position est ouverte mais que son deal
  d'entree est introuvable (terminal fraichement demarre, historique pas encore
  synchronise), le passage s'arrete en erreur au lieu de supposer un compte vierge.
- **Depots / retraits** n'entrent ni dans le pic de solde ni dans le P&L du jour.
- **Sortie a break-even** : sous `loss_tolerance_pct` du solde, ce n'est pas une
  perte (sinon 3 break-even declencheraient la pause « 3 pertes de suite »).

## Reglages ([agents] dans le TOML)

Voir `configs/live_1000usd.toml`. Une valeur a 0 (ou vide) desactive la regle.
Les valeurs par defaut sont **prudentes mais arbitraires** : rien ici n'a ete
optimise sur des donnees. A ajuster apres quelques semaines de resultats demo.

| Cle | Defaut live | Effet |
|---|---|---|
| `entry_mode` | `fresh` | `trend` rend l'ancien comportement (entrer sur l'etat courant) |
| `fresh_window_bars` | 2 | un croisement vieux de 1 bougie est encore valide |
| `trade_hours_utc` | `[6, 20]` | session autorisee pour les entrees |
| `friday_flatten_hour_utc` | 20.75 | cloture avant le week-end |
| `max_trades_per_day` | 3 | entrees par jour UTC |
| `max_daily_loss_pct` | 2.0 | blocage des entrees (0 pour le compte 10 USD) |
| `breakeven_at_r` | 1.0 | SL a l'entree apres +1R ; compromis : protege les gains mais coupe des trades qui auraient atteint le TP |

## Reprendre apres un arret sur drawdown

Quand le drawdown depasse `risk.max_drawdown_pct`, le bot ferme la position et
**reste a l'arret** (annotation `DRAWDOWN MAX` dans le job). Il n'y a pas de
reprise automatique : analyser d'abord, puis renseigner

```toml
track_since = "2026-11-24T08:30"   # date et heure UTC actuelles
```

Le pic de solde est alors recalcule a partir de ce moment. Une simple date
(`"2026-11-24"`) vaut minuit UTC : si la perte a eu lieu depuis, le bot reste bloque.

## Premier test

1. `Actions > bot-mt5-15m > Run workflow` : la case **dry_run** est cochee par
   defaut, aucun ordre n'est envoye.
2. Ouvrir le job : le **resume** affiche solde, signal, avis de chaque agent et
   les actions qui auraient lieu (`DRY-RUN open: ...`).
3. Relancer avec dry_run decoche pour un vrai passage demo, ou attendre le cron.

## Limites

- Entre deux passages, seuls les SL/TP serveur protegent la position.
- Le break-even et le trailing ne se declenchent qu'aux passages (toutes les 15 min).
- Le fuseau serveur MT5 est detecte automatiquement a partir du dernier tick. Juste
  apres le demarrage du terminal ce tick peut etre ancien et fausser la detection
  de 30 a 60 min : l'agent Marche bloque alors les entrees (« bougie dans le futur »)
  au lieu de trader sur de mauvaises heures. Si cela se repete, lire le decalage
  dans le journal du premier passage et le fixer dans `[mt5] server_utc_offset`.
- Le P&L « du jour » inclut le flottant d'une position ouverte la veille.
- Cette logique n'a ete testee qu'avec un faux terminal MT5 (le vrai module est
  Windows-seulement) : le premier passage en dry-run reste la vraie verification.
- Depot public : les journaux et resumes du job (solde, equity) sont lisibles par
  tous. Les secrets, eux, sont masques par GitHub.
