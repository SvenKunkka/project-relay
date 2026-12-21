"""Redact identifiers before they reach logs or exported diagnostics."""

import re

_OPEN_ID = re.compile(r'ou_[A-Za-z0-9_]+')
_SECRET = re.compile(r'(cli_[A-Za-z0-9]+|Bearer\s+[A-Za-z0-9._\-]+|sample-encrypt-key|sample-verify-token)')


def redact(value):
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items() if key != 'raw_held'}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if not isinstance(value, str):
        return value
    text = _OPEN_ID.sub('ou_redacted', value)
    return _SECRET.sub('[redacted]', text)
