from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.deps import get_baseline_repository, get_current_user_id
from app.db.mongo import BaselineRepository
from app.schemas.contracts import BaselineProfileIn, BaselineProfileOut

router = APIRouter(prefix="/api/baseline", tags=["baseline"])


@router.put("", response_model=BaselineProfileOut)
async def upsert_baseline(
    payload: BaselineProfileIn,
    user_id: Annotated[str, Depends(get_current_user_id)],
    baseline_repo: Annotated[BaselineRepository, Depends(get_baseline_repository)],
) -> BaselineProfileOut:
    """Create or update the authenticated user's BaselineProfile."""
    return await baseline_repo.upsert(user_id, payload)


@router.get("", response_model=BaselineProfileOut)
async def get_baseline(
    user_id: Annotated[str, Depends(get_current_user_id)],
    baseline_repo: Annotated[BaselineRepository, Depends(get_baseline_repository)],
) -> BaselineProfileOut:
    """Return the authenticated user's BaselineProfile or 404 if not found."""
    baseline = await baseline_repo.get_by_user(user_id)
    if baseline is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Baseline profile not found.",
        )
    return baseline
