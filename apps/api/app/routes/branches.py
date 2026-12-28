from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.deps import (
    get_baseline_repository,
    get_branch_repository,
    get_current_user_id,
)
from app.db.mongo import BaselineRepository, BranchRepository
from app.db.redis_client import compute_scenario_hash
from app.engine.math_engine import simulate_scenario
from app.schemas.contracts import (
    DeleteBranchResponse,
    ScenarioBranchCreate,
    ScenarioBranchFork,
    ScenarioBranchOut,
)

router = APIRouter(prefix="/api/branches", tags=["branches"])

_FORK_SUFFIX = " (Fork)"
_MAX_TITLE_LENGTH = 200


def _default_fork_title(parent_title: str) -> str:
    max_prefix = _MAX_TITLE_LENGTH - len(_FORK_SUFFIX)
    return f"{parent_title[:max_prefix]}{_FORK_SUFFIX}"


@router.get("", response_model=list[ScenarioBranchOut])
async def list_branches(
    user_id: Annotated[str, Depends(get_current_user_id)],
    branch_repo: Annotated[BranchRepository, Depends(get_branch_repository)],
) -> list[ScenarioBranchOut]:
    """List all saved scenario branches for the user, newest first."""
    return await branch_repo.list_by_user(user_id)


@router.post("", response_model=ScenarioBranchOut, status_code=status.HTTP_201_CREATED)
async def create_branch(
    payload: ScenarioBranchCreate,
    user_id: Annotated[str, Depends(get_current_user_id)],
    baseline_repo: Annotated[BaselineRepository, Depends(get_baseline_repository)],
    branch_repo: Annotated[BranchRepository, Depends(get_branch_repository)],
) -> ScenarioBranchOut:
    """Compute GroundTruthReport from user baseline + overrides and save a branch."""
    baseline = await baseline_repo.get_by_user(user_id)
    if baseline is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Baseline profile not found. Create a baseline first via PUT /api/baseline.",
        )

    if payload.parentBranchId is not None:
        parent = await branch_repo.get_by_id(user_id, payload.parentBranchId)
        if parent is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent branch not found.",
            )

    base_profile = baseline.to_baseline_profile()
    ground_truth = simulate_scenario(base_profile, payload.overrides)
    scenario_hash = compute_scenario_hash(base_profile, payload.overrides)

    return await branch_repo.create(
        user_id=user_id,
        baseline_id=baseline.id,
        parent_branch_id=payload.parentBranchId,
        title=payload.title,
        scenario_hash=scenario_hash,
        overrides=payload.overrides,
        ground_truth=ground_truth,
    )


@router.post(
    "/{branch_id}/fork",
    response_model=ScenarioBranchOut,
    status_code=status.HTTP_201_CREATED,
)
async def fork_branch(
    branch_id: str,
    user_id: Annotated[str, Depends(get_current_user_id)],
    baseline_repo: Annotated[BaselineRepository, Depends(get_baseline_repository)],
    branch_repo: Annotated[BranchRepository, Depends(get_branch_repository)],
    payload: ScenarioBranchFork | None = None,
) -> ScenarioBranchOut:
    """Clone an existing branch into a new child branch and recompute groundTruth."""
    parent = await branch_repo.get_by_id(user_id, branch_id)
    if parent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Scenario branch not found.",
        )

    baseline = await baseline_repo.get_by_user(user_id)
    if baseline is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Baseline profile not found.",
        )

    overrides = (
        payload.overrides
        if payload is not None and payload.overrides is not None
        else parent.overrides.model_copy(deep=True)
    )
    title = (
        payload.title
        if payload is not None and payload.title is not None
        else _default_fork_title(parent.title)
    )

    base_profile = baseline.to_baseline_profile()
    ground_truth = simulate_scenario(base_profile, overrides)
    scenario_hash = compute_scenario_hash(base_profile, overrides)

    return await branch_repo.create(
        user_id=user_id,
        baseline_id=baseline.id,
        parent_branch_id=parent.id,
        title=title,
        scenario_hash=scenario_hash,
        overrides=overrides,
        ground_truth=ground_truth,
    )


@router.delete("/{branch_id}", response_model=DeleteBranchResponse)
async def delete_branch(
    branch_id: str,
    user_id: Annotated[str, Depends(get_current_user_id)],
    branch_repo: Annotated[BranchRepository, Depends(get_branch_repository)],
) -> DeleteBranchResponse:
    """Delete a user-owned scenario branch or return 404 if not found."""
    deleted = await branch_repo.delete(user_id, branch_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Scenario branch not found.",
        )
    return DeleteBranchResponse(deleted=True, id=branch_id)
