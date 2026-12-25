from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.deps import CurrentUser
from app.memory import service as memory_service

router = APIRouter(prefix="/api/v1", tags=["memory"])

Category = Literal["profile", "preference", "habit", "goal", "project", "rule"]


class MemoryCreate(BaseModel):
    category: Category = "preference"
    value: str = Field(min_length=1, max_length=500)
    scope: str = Field(default="", max_length=300)


class MemoryUpdate(BaseModel):
    expected_version: int = Field(ge=1)
    category: Category | None = None
    value: str | None = Field(default=None, min_length=1, max_length=500)
    scope: str | None = Field(default=None, max_length=300)
    status: Literal["active", "archived"] | None = None


class CandidateDecision(BaseModel):
    decision: Literal["accept", "reject"]
    value: str | None = Field(default=None, min_length=1, max_length=500)


class MemorySettingsUpdate(BaseModel):
    mode: Literal["auto", "suggest", "off"]


@router.get("/memories")
def list_memories(user: CurrentUser) -> dict:
    return {"items": memory_service.list_memories(user["id"])}


@router.get("/memories/profile")
def memory_profile(user: CurrentUser) -> dict:
    return memory_service.profile(user["id"])


@router.post("/memories", status_code=201)
def create_memory(body: MemoryCreate, user: CurrentUser) -> dict:
    return memory_service.create_memory(
        user["id"],
        category=body.category,
        value=body.value,
        scope=body.scope,
    )


@router.patch("/memories/{memory_id}")
def update_memory(memory_id: int, body: MemoryUpdate, user: CurrentUser) -> dict:
    return memory_service.update_memory(
        user["id"],
        memory_id,
        body.expected_version,
        category=body.category,
        value=body.value,
        scope=body.scope,
        status=body.status,
    )


@router.get("/memories/{memory_id}/versions")
def memory_versions(memory_id: int, user: CurrentUser) -> dict:
    return {"items": memory_service.list_versions(user["id"], memory_id)}


@router.get("/memory-candidates")
def list_candidates(
    user: CurrentUser, conversation_id: int | None = None
) -> dict:
    return {"items": memory_service.list_candidates(user["id"], conversation_id)}


@router.post("/memory-candidates/{candidate_id}/decision")
def decide_candidate(
    candidate_id: int, body: CandidateDecision, user: CurrentUser
) -> dict:
    return memory_service.decide_candidate(
        user["id"], candidate_id, body.decision, body.value
    )


@router.get("/memory-settings")
def get_memory_settings(user: CurrentUser) -> dict:
    return memory_service.get_memory_settings(user["id"])


@router.patch("/memory-settings")
def set_memory_settings(body: MemorySettingsUpdate, user: CurrentUser) -> dict:
    return memory_service.set_memory_settings(user["id"], body.mode)
