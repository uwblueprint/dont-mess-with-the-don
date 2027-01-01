from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import get_current_user, require_admin
from app.dependencies.services import get_form_template_service
from app.models import get_session
from app.models.form_template import FeedbackFormUpdate, FormTemplateRead
from app.services.implementations.form_template_service import FormTemplateService

router = APIRouter(prefix="/feedback-form", tags=["feedback-form"])


@router.get("", response_model=FormTemplateRead, dependencies=[Depends(get_current_user)])
async def get_feedback_form(
    session: AsyncSession = Depends(get_session),
    form_template_service: FormTemplateService = Depends(get_form_template_service),
) -> FormTemplateRead:
    """Get the current feedback form, which is the same for every event"""
    form = await form_template_service.get_feedback_form(session)
    if not form:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No feedback form yet")
    return FormTemplateRead.model_validate(form)


@router.put("", response_model=FormTemplateRead, dependencies=[Depends(require_admin)])
async def save_feedback_form(
    form: FeedbackFormUpdate,
    session: AsyncSession = Depends(get_session),
    form_template_service: FormTemplateService = Depends(get_form_template_service),
) -> FormTemplateRead:
    """Save a new version of the feedback form. Earlier versions and their answers are kept."""
    saved = await form_template_service.save_feedback_form(session, form)
    return FormTemplateRead.model_validate(saved)
