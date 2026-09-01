"""Continuous monitor (W2-D): session-aware asyncio loop, price feed,
co-trigger alerts. The Alpaca websocket news stream is a feature-flagged
future transport riding on :mod:`.backoff`; the polling loop is the default.
"""
