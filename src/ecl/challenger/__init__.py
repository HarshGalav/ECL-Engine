"""Benchmark and challenger models (build prompt Phase 5, ADR 0023).

Nothing in this package feeds the booked ECL. ``ecl.engine`` and ``ecl.run`` never import it
(a test enforces that), and its results go to ``runs/<id>/challenger``.
"""
