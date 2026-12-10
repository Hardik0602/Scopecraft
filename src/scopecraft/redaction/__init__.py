"""Redaction: replace confidential text with placeholders before any cloud call.

Kept import-light on purpose: `config.models` imports `redaction.secrets`, so this
package must not import the config package at import time.
"""
