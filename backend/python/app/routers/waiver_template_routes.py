from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.dependencies.auth import require_admin
from app.dependencies.services import get_storage_service
from app.models import get_session
from app.models.waiver_template import WaiverTemplate, WaiverTemplateCreate, WaiverTemplateRead
from app.serializers.waiver_template import waiver_template_read
from app.services.interfaces.storage_service import IStorageService

router = APIRouter(
    prefix="/waiver-templates", tags=["waiver-templates"], dependencies=[Depends(require_admin)]
)


@router.get("", response_model=list[WaiverTemplateRead])
async def get_waiver_templates(
    session: AsyncSession = Depends(get_session),
    storage: IStorageService = Depends(get_storage_service),
) -> list[WaiverTemplateRead]:
    """All waiver templates, newest first"""
    result = await session.execute(
        select(WaiverTemplate).order_by(col(WaiverTemplate.created_at).desc())
    )
    return [waiver_template_read(template, storage) for template in result.scalars()]


@router.post("", response_model=WaiverTemplateRead, status_code=status.HTTP_201_CREATED)
async def create_waiver_template(
    data: WaiverTemplateCreate,
    session: AsyncSession = Depends(get_session),
    storage: IStorageService = Depends(get_storage_service),
) -> WaiverTemplateRead:
    """Create a waiver template from an uploaded PDF. Templates can't be edited or deleted."""
    template = WaiverTemplate(**data.model_dump())
    session.add(template)
    await session.commit()
    return waiver_template_read(template, storage)
