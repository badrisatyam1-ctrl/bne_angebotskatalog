# Router for institution
import logging
import os
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import exc

from ..auth import Editor, get_editor, require_redaktion
from ..images import clear_image, remove_images, replace_image
from ..models import InstitutionCreate, InstitutionOut, InstitutionUpdate
from ..database import get_async_session
from ..institutions import Agent, Institution, Offer
from .owned import OWNED_FIELDS, set_owned_rows

logger = logging.getLogger(__name__)

router = APIRouter()


async def _get_institution(db: AsyncSession, institution_id: UUID) -> Institution:
    result = await db.execute(select(Institution).where(Institution.id == institution_id))
    institution = result.scalar_one_or_none()
    if institution is None:
        raise HTTPException(status_code=404, detail="Institution not found")
    return institution


@router.post(
    "/",
    response_model=InstitutionOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_redaktion)],
)
async def create_institution(
    institution: InstitutionCreate,
    db: AsyncSession = Depends(get_async_session),
):
    try:
        db_institution = Institution(**institution.model_dump(exclude=OWNED_FIELDS))
        set_owned_rows(db_institution, institution)
        db.add(db_institution)
        await db.commit()
        await db.refresh(db_institution)
        return db_institution
    except exc.IntegrityError as e:
        await db.rollback()
        logger.warning("Creating an institution violated a constraint: %s", e)
        raise HTTPException(status_code=400, detail="Constraint violation")
    except Exception:
        await db.rollback()
        logger.exception("Creating an institution failed")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.get("/{institution_id}", response_model=InstitutionOut)
async def get_institution(
    institution_id: UUID,
    db: AsyncSession = Depends(get_async_session),
):
    try:
        result = await db.execute(select(Institution).where(Institution.id == institution_id))
        institution = result.scalar_one_or_none()
        
        if institution is None:
            raise HTTPException(
                status_code=404,
                detail="Institution not found"
            )
            
        return institution
    except HTTPException:
        raise
    except Exception:
        logger.exception("Reading institution %s failed", institution_id)
        raise HTTPException(status_code=500, detail="Internal server error")

@router.get("/", response_model=list[InstitutionOut])
async def get_institutions(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1),
    db: AsyncSession = Depends(get_async_session),
):
    try:
        result = await db.execute(
            select(Institution).order_by(Institution.name, Institution.id).offset(skip).limit(limit)
        )
        institutions = result.scalars().all()
        return institutions
    except Exception:
        logger.exception("Listing institutions failed")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.put("/{institution_id}", response_model=InstitutionOut)
async def update_institution(
    institution_id: UUID,
    institution_update: InstitutionUpdate,
    db: AsyncSession = Depends(get_async_session),
    editor: Editor = Depends(get_editor),
):
    editor.ensure_can_edit(institution_id)
    try:
        # Fetch the existing institution
        result = await db.execute(select(Institution).where(Institution.id == institution_id))
        db_institution = result.scalar_one_or_none()
        
        if db_institution is None:
            raise HTTPException(
                status_code=404,
                detail="Institution not found"
            )

        changes = institution_update.model_dump(exclude_unset=True, exclude=OWNED_FIELDS)
        if (
            not editor.is_redaktion
            and changes.get("institution_type", db_institution.institution_type) != db_institution.institution_type
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the redaktion may change the institution type",
            )
        for key, value in changes.items():
            setattr(db_institution, key, value)
        set_owned_rows(db_institution, institution_update)

        await db.commit()
        await db.refresh(db_institution)
        return db_institution
    except HTTPException:
        raise
    except exc.IntegrityError as e:
        await db.rollback()
        logger.warning("Updating institution %s violated a constraint: %s", institution_id, e)
        raise HTTPException(status_code=400, detail="Constraint violation")
    except Exception:
        await db.rollback()
        logger.exception("Updating institution %s failed", institution_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete(
    "/{institution_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_redaktion)],
)
async def delete_institution(
    institution_id: UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """Delete the institution with its offers and agents, and all their images.

    MariaDB would cascade to offers and agents by itself, but not to their
    address and link rows: deleting them through the ORM removes those too.
    """
    try:
        institution = await _get_institution(db, institution_id)
        image_urls = [institution.logo_url]
        for model in (Offer, Agent):
            rows = await db.execute(select(model).where(model.institution_id == institution_id))
            for row in rows.scalars().all():
                image_urls.append(row.image_url)
                await db.delete(row)
        await db.delete(institution)
        await db.commit()
    except HTTPException:
        raise
    except Exception:
        await db.rollback()
        logger.exception("Deleting institution %s failed", institution_id)
        raise HTTPException(status_code=500, detail="Internal server error")
    await remove_images(*image_urls)


@router.put(
    "/{institution_id}/logo",
    response_model=InstitutionOut,
    dependencies=[Depends(require_redaktion)],
)
async def upload_logo(
    institution_id: UUID,
    file: UploadFile,
    db: AsyncSession = Depends(get_async_session),
):
    """PNG, JPEG or WebP up to 5 MB; replaces (and deletes) the previous logo."""
    try:
        institution = await _get_institution(db, institution_id)
        await replace_image(db, institution, "logo_url", file)
        await db.refresh(institution)
        return institution
    except HTTPException:
        raise
    except Exception:
        logger.exception("Uploading the logo of institution %s failed", institution_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete(
    "/{institution_id}/logo",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_redaktion)],
)
async def delete_logo(
    institution_id: UUID,
    db: AsyncSession = Depends(get_async_session),
):
    try:
        await clear_image(db, await _get_institution(db, institution_id), "logo_url")
    except HTTPException:
        raise
    except Exception:
        await db.rollback()
        logger.exception("Deleting the logo of institution %s failed", institution_id)
        raise HTTPException(status_code=500, detail="Internal server error")
