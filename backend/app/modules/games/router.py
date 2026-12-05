"""Games library API (الألعاب), approved 2026-12-05.

/api/v1/games            all active games (optional ?category=) + category counts
/api/v1/games/{id}       one game, with its server-built embed URL
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.games.catalog import CATEGORIES
from app.modules.games.repository import GameRepository
from app.modules.games.schemas import Category, GameCategory, GameList, GameOut
from app.shared.errors.exceptions import NotFoundError

router = APIRouter(prefix="/api/v1/games", tags=["games"])

GAME_NOT_FOUND = "اللعبة غير موجودة"


def get_repo(db: TeacherDatabase = Depends(get_teacher_database)) -> GameRepository:
    return GameRepository(db)


@router.get("", response_model=GameList, summary="Ready-made games library")
async def list_games(
    category: Category | None = Query(default=None),
    repo: GameRepository = Depends(get_repo),
) -> GameList:
    every = [GameOut.from_row(r) for r in await repo.list_active()]
    counts = {key: 0 for key in CATEGORIES}
    for game in every:
        counts[game.category] += 1
    items = every if category is None else [g for g in every if g.category == category]
    return GameList(
        items=items,
        categories=[GameCategory(key=k, label=CATEGORIES[k], count=c) for k, c in counts.items() if c],
        total=len(every),
    )


@router.get("/{game_id}", response_model=GameOut, summary="One game")
async def get_game(game_id: UUID, repo: GameRepository = Depends(get_repo)) -> GameOut:
    row = await repo.get(game_id)
    if row is None:
        raise NotFoundError(GAME_NOT_FOUND)
    return GameOut.from_row(row)
