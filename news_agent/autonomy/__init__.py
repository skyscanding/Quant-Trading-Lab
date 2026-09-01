"""Autonomy layer (W3-H): the agent adjusts itself — inside hard bounds.

Discipline: the LLM (or any decision logic) only ever PROPOSES bounded,
validated ``Directive`` data records; :mod:`.guard` is the deterministic
authority on what any directive may contain, and nothing here can widen its
bounds at runtime. Alerts-only is a guard invariant, not a convention.
"""
