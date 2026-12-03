# Router for offers
import logging
import os
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import exc, and_
from typing import List, Optional
from uuid import UUID

from ..auth import Editor, get_editor
from ..images import clear_image, remove_images, replace_image
from ..models import OfferCreate, OfferOut, OfferUpdate
from ..database import get_async_session
from ..institutions import Agent, Offer, OfferLocation, OfferTargetGroup, OfferSdg
from .owned import OWNED_FIELDS, set_owned_rows

logger = logging.getLogger(__name__)

router = APIRouter()

JOIN_FIELDS = {"locations", "target_groups", "sdgs"}


def _join_rows(current: list, column: str, values: list, model: type) -> list:
    """Rows for `values`, reusing existing rows so an unchanged composite key isn't deleted and re-inserted."""
    existing = {getattr(row, column): row for row in current}
    return [existing.get(value) or model(**{column: value}) for value in dict.fromkeys(values)]


async def _ensure_agent_of_institution(db: AsyncSession, agent_id: UUID | None, institution_id: UUID) -> None:
    """The contact agent of an offer must be an agent of the offer's institution."""
    if agent_id is None:
        return
    agent = await db.get(Agent, agent_id)
    if agent is None or agent.institution_id != institution_id:
        raise HTTPException(status_code=400, detail="Agent does not belong to the offer's institution")


@router.post("/", response_model=OfferOut, status_code=status.HTTP_201_CREATED)
async def create_offer(
    offer: OfferCreate,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    editor.ensure_can_edit(offer.institution_id)
    try:
        await _ensure_agent_of_institution(db, offer.agent_id, offer.institution_id)
        db_offer = Offer(
            **offer.model_dump(exclude=JOIN_FIELDS | OWNED_FIELDS),
            location_rows=_join_rows([], "location", offer.locations, OfferLocation),
            target_group_rows=_join_rows([], "target_group", offer.target_groups, OfferTargetGroup),
            sdg_rows=_join_rows([], "sdg", offer.sdgs, OfferSdg),
        )
        set_owned_rows(db_offer, offer)
        db.add(db_offer)
        await db.commit()
        await db.refresh(db_offer)
        return db_offer
    except HTTPException:
        raise
    except exc.IntegrityError as e:
        await db.rollback()
        logger.warning("Creating an offer violated a constraint: %s", e)
        raise HTTPException(status_code=400, detail="Constraint violation")
    except Exception:
        await db.rollback()
        logger.exception("Creating an offer failed")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.get("/{offer_id}", response_model=OfferOut)
async def get_offer(
    offer_id: UUID,
    db: AsyncSession = Depends(get_async_session),
):
    try:
        result = await db.execute(select(Offer).where(Offer.id == offer_id))
        offer = result.scalar_one_or_none()
        
        if offer is None:
            raise HTTPException(
                status_code=404,
                detail="Offer not found"
            )
            
        return offer
    except HTTPException:
        raise
    except Exception:
        logger.exception("Reading offer %s failed", offer_id)
        raise HTTPException(status_code=500, detail="Internal server error")

@router.get("/", response_model=List[OfferOut])
async def get_offers(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1),
    institution_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_async_session),
):
    try:
        query = select(Offer).order_by(Offer.name, Offer.id)
        if institution_id is not None:
            query = query.where(Offer.institution_id == institution_id)
        result = await db.execute(query.offset(skip).limit(limit))
        offers = result.scalars().all()
        return offers
    except Exception:
        logger.exception("Listing offers failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.put("/{offer_id}", response_model=OfferOut)
async def update_offer(
    offer_id: UUID,
    offer_update: OfferUpdate,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    try:
        # Get the existing offer
        result = await db.execute(select(Offer).where(Offer.id == offer_id))
        db_offer = result.scalar_one_or_none()
        
        if db_offer is None:
            raise HTTPException(
                status_code=404,
                detail="Offer not found"
            )

        editor.ensure_can_edit(db_offer.institution_id)
        # Moving the offer needs the right to edit the target institution too
        if offer_update.institution_id is not None:
            editor.ensure_can_edit(offer_update.institution_id)

        changes = offer_update.model_dump(exclude_unset=True, exclude=JOIN_FIELDS | OWNED_FIELDS)
        if changes.keys() & {"agent_id", "institution_id"}:
            await _ensure_agent_of_institution(
                db,
                changes.get("agent_id", db_offer.agent_id),
                changes.get("institution_id", db_offer.institution_id),
            )
        for key, value in changes.items():
            setattr(db_offer, key, value)
        set_owned_rows(db_offer, offer_update)
        if offer_update.locations is not None:
            db_offer.location_rows = _join_rows(
                db_offer.location_rows, "location", offer_update.locations, OfferLocation
            )
        if offer_update.target_groups is not None:
            db_offer.target_group_rows = _join_rows(
                db_offer.target_group_rows, "target_group", offer_update.target_groups, OfferTargetGroup
            )
        if offer_update.sdgs is not None:
            db_offer.sdg_rows = _join_rows(db_offer.sdg_rows, "sdg", offer_update.sdgs, OfferSdg)

        await db.commit()
        await db.refresh(db_offer)
        return db_offer
    except HTTPException:
        raise
    except exc.IntegrityError as e:
        await db.rollback()
        logger.warning("Updating offer %s violated a constraint: %s", offer_id, e)
        raise HTTPException(status_code=400, detail="Constraint violation")
    except Exception:
        await db.rollback()
        logger.exception("Updating offer %s failed", offer_id)
        raise HTTPException(status_code=500, detail="Internal server error")

@router.delete("/{offer_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_offer(
    offer_id: UUID,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    try:
        offer = await _get_editable_offer(db, offer_id, editor)
        await db.delete(offer)
        await db.commit()
    except HTTPException:
        raise
    except Exception:
        await db.rollback()
        logger.exception("Deleting offer %s failed", offer_id)
        raise HTTPException(status_code=500, detail="Internal server error")
    await remove_images(offer.image_url)


async def _get_editable_offer(db: AsyncSession, offer_id: UUID, editor: Editor) -> Offer:
    """The offer, if it exists (404) and the editor may edit its institution (403)."""
    result = await db.execute(select(Offer).where(Offer.id == offer_id))
    offer = result.scalar_one_or_none()
    if offer is None:
        raise HTTPException(status_code=404, detail="Offer not found")
    editor.ensure_can_edit(offer.institution_id)
    return offer


@router.put("/{offer_id}/image", response_model=OfferOut)
async def upload_image(
    offer_id: UUID,
    file: UploadFile,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    """PNG, JPEG or WebP up to 5 MB; replaces (and deletes) the previous image."""
    try:
        offer = await _get_editable_offer(db, offer_id, editor)
        await replace_image(db, offer, "image_url", file)
        await db.refresh(offer)
        return offer
    except HTTPException:
        raise
    except Exception:
        logger.exception("Uploading the image of offer %s failed", offer_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/{offer_id}/image", status_code=status.HTTP_204_NO_CONTENT)
async def delete_image(
    offer_id: UUID,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    try:
        await clear_image(db, await _get_editable_offer(db, offer_id, editor), "image_url")
    except HTTPException:
        raise
    except Exception:
        await db.rollback()
        logger.exception("Deleting the image of offer %s failed", offer_id)
        raise HTTPException(status_code=500, detail="Internal server error")
