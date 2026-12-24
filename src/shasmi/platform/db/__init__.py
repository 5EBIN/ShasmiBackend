"""Database plumbing: engine factory (pool and pooler mode) and per-transaction tenant binding.

The only package that calls set_config (RBAC gate RB-04). Queries live in `shasmi.adapters.db`.
"""
