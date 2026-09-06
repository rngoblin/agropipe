"""Application protocol between the authoritative A plane and LLM B plane.

The package root imports neither plane. Deployments import the explicit
``server_a`` or ``server_b`` module so their runtime dependency graphs remain
separate.
"""
