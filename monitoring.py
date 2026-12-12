"""Process-local safeguards. Read switches once on startup, no network or UI dependencies."""

import os


_DISABLED = frozenset(value.strip() for value in os.getenv('STOCK_APP_DISABLE', '').split(','))


def enabled(feature):
    return feature not in _DISABLED
