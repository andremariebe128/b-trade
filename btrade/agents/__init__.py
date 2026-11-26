"""Sous-agents du mode « un passage » (cron GitHub Actions).

Chaque passage demarre a froid et ne conserve rien en memoire. Le travail est
reparti entre cinq agents, coordonnes par le superviseur :

    MarketAgent     le marche est-il exploitable maintenant ?
    SignalAgent     la strategie donne-t-elle un signal *frais* ?
    RiskAgent       a-t-on le droit d'ouvrir / faut-il tout fermer ?
    ExecutionAgent  envoie les ordres, de facon idempotente
    Supervisor      relit l'etat chez le broker, orchestre, rend compte

Le broker est l'unique source de verite : un passage rate, retarde ou rejoue
ne peut donc ni dupliquer une position, ni oublier une protection.
"""

from .execution import AgentBroker, ExecutionAgent
from .ledger import BrokerLedger, LedgerView
from .market import MarketAgent, MarketView
from .risk_agent import RiskAgent
from .signal_agent import SignalAgent, SignalView
from .supervisor import RunReport, Supervisor
from .verdict import Verdict

__all__ = [
    "AgentBroker",
    "BrokerLedger",
    "ExecutionAgent",
    "LedgerView",
    "MarketAgent",
    "MarketView",
    "RiskAgent",
    "RunReport",
    "SignalAgent",
    "SignalView",
    "Supervisor",
    "Verdict",
]
