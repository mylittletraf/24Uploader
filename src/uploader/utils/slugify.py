from slugify import slugify as _slugify


def slugify(text: str, max_length: int = 120) -> str:
    return _slugify(text, max_length=max_length)


def transliterate(text: str) -> str:
    """Kept for backward compat — returns the slug-safe ASCII form."""
    return slugify(text)
