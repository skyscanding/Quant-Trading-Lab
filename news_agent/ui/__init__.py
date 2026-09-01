"""Desktop UI (W4): PySide6 shell over the monitor engine.

Layering rule: :mod:`.state` (the ApiState snapshot builder) has ZERO Qt
imports and is fully unit-tested headless; the Qt layer only renders
snapshots and forwards button presses to the engine/store.
"""
