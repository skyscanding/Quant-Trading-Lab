"""Test package marker.

Makes ``tests`` a real package so shared helpers live at a stable import
path (``tests.factories``) rather than being imported across sibling test
modules — a rename of any ``test_*.py`` no longer aborts collection (D24).
"""
