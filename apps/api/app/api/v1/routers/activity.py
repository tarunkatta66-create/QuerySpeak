from fastapi import APIRouter, Depends, Query

from app.api.v1.deps import get_current_user
from app.models.models import User
from app.services.write_plans import get_user_activity, undo_sandbox_write

router = APIRouter(tags=["Activity & Undo"])


@router.post("/undo/{undo_id}")
async def undo_write(
    undo_id: int,
    current_user: User = Depends(get_current_user),
):
    return await undo_sandbox_write(current_user.id, undo_id)


@router.get("/activity")
async def list_activity(
    limit: int = Query(30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    items = await get_user_activity(current_user.id, limit=limit)
    return {"items": items}
