"""Takes secrets, and optionally money amounts, out of text before it reaches the model or memory.

Every event is cleaned here on its way into the records, whatever its source was told to leave out:
asking a model or a person not to paste a key is not enough, so it is done in code.

- ``redact`` masks keys, tokens, passwords in URLs and assignments, private keys and long opaque strings.
- ``mask_amounts`` masks money amounts and percentages, for memories that should say *that* a figure
  exists and where it lives, not the figure itself. A profile turns it on or off (``mask_amounts``).
"""

import re

MASK = "[redacted]"
AMOUNT_MASK = "[amount: see live data]"

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                          # AWS access key id
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{16,}"),              # Anthropic / OpenAI style keys
    re.compile(r"\bpa-[A-Za-z0-9_\-]{20,}"),                       # Voyage AI keys
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),                   # GitHub tokens
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),                # Slack tokens
    re.compile(r"\bdp\.(?:st|ct|sa|scim|audit)\.[A-Za-z0-9_\-.]{16,}"),  # Doppler tokens
    re.compile(r"\bctx_[A-Za-z0-9_\-]{20,}"),                      # this engine's personal tokens
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWTs
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}"),
]
# user:password@ in any URL keeps the user and host, loses the password.
_URL_PASSWORD = re.compile(r"([a-z][a-z0-9+.\-]*://[^:/@\s]+:)([^@\s]+)(@)", re.IGNORECASE)
# NAME_TOKEN=value, "apiKey": "value", password: value
_ASSIGNMENT = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL)[A-Z0-9_]*\"?\s*[:=]\s*\"?)([^\s\"',;]{6,})"
)
# Long mixed-case-and-digit strings are almost always keys. Lower-case hex (git hashes) is left alone.
_OPAQUE = re.compile(
    r"\b(?=[A-Za-z0-9+/_\-]*[a-z])(?=[A-Za-z0-9+/_\-]*[A-Z])(?=[A-Za-z0-9+/_\-]*[0-9])[A-Za-z0-9+/_\-]{32,}={0,2}"
)

_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_SCALE = r"(?:\s?(?:lakh|lakhs|lac|crore|crores|cr|k|K|L|mn|m|million|bn|billion))?"
_CURRENCY = r"(?:₹|Rs\.?|INR|USD|US\$|A\$|C\$|\$|€|EUR|£|GBP|¥|JPY)"
_AMOUNT_PATTERNS = [
    # $250, US$ 1.5k, €40, ₹75,000, Rs. 1.2 lakh, 3,000 EUR
    re.compile(rf"{_CURRENCY}\s?{_NUMBER}(?:\s?[–-]\s?{_CURRENCY}?\s?{_NUMBER})?{_SCALE}\b", re.IGNORECASE),
    re.compile(rf"\b{_NUMBER}{_SCALE}\s?(?:USD|EUR|GBP|INR|dollars|euros|pounds|rupees)\b", re.IGNORECASE),
    # amounts named by their scale alone: 1.2 lakh, 3-25 crore
    re.compile(rf"\b{_NUMBER}(?:\s?[–-]\s?{_NUMBER})?\s?(?:lakh|lakhs|lac|crore|crores)\b", re.IGNORECASE),
    # 12%, 3.5 per cent
    re.compile(rf"\b{_NUMBER}\s?(?:%|per\s?cent|percent)", re.IGNORECASE),
]


def env_values(text, minimum=8):
    """Values from a .env-style file, to be masked wherever they appear."""
    values = set()
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            if len(value) >= minimum:
                values.add(value)
    return values


def redact(text, known=()):
    """Masks secrets. `known` are exact values (for example this process's own secrets) to mask too."""
    if not text:
        return text
    for value in sorted(known, key=len, reverse=True):
        if value:
            text = text.replace(value, MASK)
    text = _URL_PASSWORD.sub(lambda m: m.group(1) + MASK + m.group(3), text)
    for pattern in _PATTERNS:
        text = pattern.sub(MASK, text)
    text = _ASSIGNMENT.sub(lambda m: m.group(1) + MASK, text)
    return _OPAQUE.sub(MASK, text)


def mask_amounts(text):
    """Masks money amounts and percentages. Dates and plain counts are left alone."""
    if not text:
        return text
    for pattern in _AMOUNT_PATTERNS:
        text = pattern.sub(AMOUNT_MASK, text)
    return text


def clean(value, amounts=False, known=()):
    """Redacts every string inside a JSON-like value, and masks amounts too when asked."""
    if isinstance(value, str):
        value = redact(value, known)
        return mask_amounts(value) if amounts else value
    if isinstance(value, list):
        return [clean(item, amounts, known) for item in value]
    if isinstance(value, tuple):
        return tuple(clean(item, amounts, known) for item in value)
    if isinstance(value, dict):
        return {key: clean(item, amounts, known) for key, item in value.items()}
    return value
