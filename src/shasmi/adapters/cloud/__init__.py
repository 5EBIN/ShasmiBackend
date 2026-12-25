"""Adapters for the CLOUD profile: object storage (S3 API), email (SMTP), secrets, clock, telemetry, flags.

The same code serves Supabase now and AWS later: Supabase Storage and AWS S3 both speak the S3 API, and
the database is reached by DSN only (the RDS seam). `shasmi.profiles.cloud` wires them from settings.
"""
