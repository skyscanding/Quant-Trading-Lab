"""Signal engine (W1-C): news -> directional candidates with ATR SL/TP.

Discipline: this package PROPOSES. Every candidate must pass through
:mod:`news_agent.risk.firewall` before it becomes a contract
``Opportunity`` — nothing here constructs one directly.
"""
