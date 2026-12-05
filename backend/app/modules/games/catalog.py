"""Game categories and the embed URL builder.

The URL is built here from the stored key, never taken from the database
or the client as a whole string: only wordwall.net can be embedded.
"""

from typing import Final

CATEGORIES: Final[dict[str, str]] = {
    "letters": "الحروف",
    "numbers": "الأرقام",
    "colors": "الألوان",
    "animals_food": "الحيوانات والطعام",
    "memory": "الذاكرة",
    "homeland": "الوطن والدين",
    "general": "أسئلة منوعة",
}

PROVIDER_ORIGINS: Final[dict[str, str]] = {"wordwall": "https://wordwall.net"}
THUMB_ORIGIN: Final[str] = "https://screens.cdn.wordwall.net"


def embed_url(provider: str, embed_key: str, template_id: int, theme_id: int) -> str:
    """Arabic player UI (`/ar/embed/`) with the template Lama chose."""
    if provider != "wordwall":
        raise ValueError(f"unknown game provider: {provider}")
    return (
        f"{PROVIDER_ORIGINS['wordwall']}/ar/embed/{embed_key}"
        f"?themeId={theme_id}&templateId={template_id}&fontStackId=0"
    )


def thumbnail_url(provider: str, embed_key: str, thumb_suffix: str) -> str:
    """Wordwall's own 400x300 preview picture of the activity."""
    if provider != "wordwall":
        raise ValueError(f"unknown game provider: {provider}")
    return f"{THUMB_ORIGIN}/400/{embed_key}{thumb_suffix}"
