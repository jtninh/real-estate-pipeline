"""Formatting shared by CSV and Google Sheets exports."""


def normalize_apn(value: str) -> str:
    """Keep the parcel identifier as text, including leading zeros."""
    return value.translate(str.maketrans("", "", "-‐‑‒–—−"))


def escape_csv(value: str) -> str:
    """Protect formula-like text and double literal leading apostrophes."""
    if value.startswith("'") or value.lstrip(" \t\n\r\v\f\ufeff").lstrip().startswith(
        ("=", "+", "-", "@", "＝", "＋", "－", "＠")
    ):
        return "'" + value
    return value


def unescape_csv(value: str) -> str:
    """Undo one layer of pipeline escaping for Sheets RAW writes."""
    if value.startswith("'") and escape_csv(value[1:]) == value:
        return value[1:]
    return value
