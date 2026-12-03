# Router for agents: the contact persons of an institution (one login = one agent)
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, status
from sqlalchemy import exc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import Editor, get_editor, get_optional_editor, require_redaktion
from ..database import get_async_session
from ..images import clear_image, remove_images, replace_image
from ..institutions import Agent, Offer
from ..models import AgentCreate, AgentOut, AgentPublicOut, AgentUpdate
from .owned import OWNED_FIELDS, set_owned_rows

logger = logging.getLogger(__name__)

router = APIRouter()

def _public_or_editor_view(model) -> dict:
    """OpenAPI entry: the endpoints return `AgentPublicOut` or `AgentOut` per agent, see `_out`."""
    return {200: {
        "model": model,
        "description": "`AgentPublicOut`; editors of the agent's institution get `AgentOut` (with `phone`).",
    }}


def _out(agent: Agent, editor: Editor | None) -> AgentPublicOut:
    """The phone number only goes to editors of the agent's institution (prototype.md D2)."""
    if editor is not None and editor.can_edit(agent.institution_id):
        return AgentOut.model_validate(agent)
    return AgentPublicOut.model_validate(agent)


async def _get_agent(db: AsyncSession, agent_id: UUID) -> Agent:
    agent = (await db.execute(select(Agent).where(Agent.id == agent_id))).scalar_one_or_none()
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent


async def _ensure_email_free(db: AsyncSession, email: str, agent_id: UUID | None = None) -> None:
    query = select(Agent.id).where(Agent.email == email)
    if agent_id is not None:
        query = query.where(Agent.id != agent_id)
    if (await db.execute(query)).first() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already used by another agent")


@router.get("/", response_model=None, responses=_public_or_editor_view(list[AgentPublicOut]))
async def get_agents(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1),
    institution_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor | None = Depends(get_optional_editor),
) -> list[AgentPublicOut]:
    try:
        query = select(Agent).order_by(Agent.last_name, Agent.first_name, Agent.id)
        if institution_id is not None:
            query = query.where(Agent.institution_id == institution_id)
        result = await db.execute(query.offset(skip).limit(limit))
        return [_out(agent, editor) for agent in result.scalars().all()]
    except Exception:
        logger.exception("Listing agents failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/{agent_id}", response_model=None, responses=_public_or_editor_view(AgentPublicOut))
async def get_agent(
    agent_id: UUID,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor | None = Depends(get_optional_editor),
) -> AgentPublicOut:
    try:
        return _out(await _get_agent(db, agent_id), editor)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Reading agent %s failed", agent_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post(
    "/",
    response_model=AgentOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_redaktion)],
)
async def create_agent(
    agent: AgentCreate,
    db: AsyncSession = Depends(get_async_session),
):
    try:
        await _ensure_email_free(db, agent.email)
        db_agent = Agent(**agent.model_dump(exclude=OWNED_FIELDS))
        set_owned_rows(db_agent, agent)
        db.add(db_agent)
        await db.commit()
        await db.refresh(db_agent)
        return db_agent
    except HTTPException:
        raise
    except exc.IntegrityError as e:
        await db.rollback()
        logger.warning("Creating an agent violated a constraint: %s", e)
        raise HTTPException(status_code=400, detail="Constraint violation")
    except Exception:
        await db.rollback()
        logger.exception("Creating an agent failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.put("/{agent_id}", response_model=AgentOut)
async def update_agent(
    agent_id: UUID,
    agent_update: AgentUpdate,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    """Redaktion, or the agent themself; only the redaktion changes email and institution (prototype.md D8)."""
    try:
        db_agent = await _get_agent(db, agent_id)
        editor.ensure_can_edit_agent(db_agent.id)

        changes = {
            key: value
            for key, value in agent_update.model_dump(exclude_unset=True, exclude=OWNED_FIELDS).items()
            if value != getattr(db_agent, key)
        }
        if not editor.is_redaktion and changes.keys() & {"email", "institution_id"}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the redaktion may change an agent's email or institution",
            )
        if "email" in changes:
            await _ensure_email_free(db, changes["email"], db_agent.id)
        if "institution_id" in changes:
            # The agent can't stay the contact of their old institution's offers
            await db.execute(update(Offer).where(Offer.agent_id == db_agent.id).values(agent_id=None))

        for key, value in changes.items():
            setattr(db_agent, key, value)
        set_owned_rows(db_agent, agent_update)

        await db.commit()
        await db.refresh(db_agent)
        return db_agent
    except HTTPException:
        raise
    except exc.IntegrityError as e:
        await db.rollback()
        logger.warning("Updating agent %s violated a constraint: %s", agent_id, e)
        raise HTTPException(status_code=400, detail="Constraint violation")
    except Exception:
        await db.rollback()
        logger.exception("Updating agent %s failed", agent_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete(
    "/{agent_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_redaktion)],
)
async def delete_agent(
    agent_id: UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """Offers the agent was the contact of stay, without a contact (`Agent.offers` backref, FK `SET NULL`)."""
    try:
        db_agent = await _get_agent(db, agent_id)
        await db.delete(db_agent)
        await db.commit()
    except HTTPException:
        raise
    except Exception:
        await db.rollback()
        logger.exception("Deleting agent %s failed", agent_id)
        raise HTTPException(status_code=500, detail="Internal server error")
    await remove_images(db_agent.image_url)


async def _get_editable_agent(db: AsyncSession, agent_id: UUID, editor: Editor) -> Agent:
    agent = await _get_agent(db, agent_id)
    editor.ensure_can_edit_agent(agent.id)
    return agent


@router.put("/{agent_id}/image", response_model=AgentOut)
async def upload_image(
    agent_id: UUID,
    file: UploadFile,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    """The agent's photo: PNG, JPEG or WebP up to 5 MB; replaces (and deletes) the previous one."""
    try:
        agent = await _get_editable_agent(db, agent_id, editor)
        await replace_image(db, agent, "image_url", file)
        await db.refresh(agent)
        return agent
    except HTTPException:
        raise
    except Exception:
        logger.exception("Uploading the photo of agent %s failed", agent_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/{agent_id}/image", status_code=status.HTTP_204_NO_CONTENT)
async def delete_image(
    agent_id: UUID,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    try:
        await clear_image(db, await _get_editable_agent(db, agent_id, editor), "image_url")
    except HTTPException:
        raise
    except Exception:
        await db.rollback()
        logger.exception("Deleting the photo of agent %s failed", agent_id)
        raise HTTPException(status_code=500, detail="Internal server error")
