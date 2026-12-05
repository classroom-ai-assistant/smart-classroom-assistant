from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.games.catalog import CATEGORIES, embed_url, thumbnail_url

Category = Literal["letters", "numbers", "colors", "animals_food", "memory", "homeland", "general"]


class GameOut(BaseModel):
    id: UUID
    title: str
    category: Category
    category_label: str
    provider: str
    embed_url: str
    thumbnail_url: str

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "GameOut":
        return cls(
            id=row["id"],
            title=row["title"],
            category=row["category"],
            category_label=CATEGORIES[row["category"]],
            provider=row["provider"],
            embed_url=embed_url(row["provider"], row["embed_key"], row["template_id"], row["theme_id"]),
            thumbnail_url=thumbnail_url(row["provider"], row["embed_key"], row["thumb_suffix"]),
        )


class GameCategory(BaseModel):
    key: Category
    label: str
    count: int


class GameList(BaseModel):
    items: list[GameOut]
    categories: list[GameCategory]
    total: int
