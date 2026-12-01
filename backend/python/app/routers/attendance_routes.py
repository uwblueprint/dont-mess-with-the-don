from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import require_admin
from app.dependencies.services import get_attendance_service
from app.models import get_session
from app.models.attendance import AttendanceCreate, AttendanceRead
from app.models.user import User
from app.services.implementations.attendance_service import AttendanceService

router = APIRouter(prefix="/attendance", tags=["attendance"], dependencies=[Depends(require_admin)])


@router.get("/{attendance_id}", response_model=AttendanceRead)
async def get_attendance(
    attendance_id: int,
    session: AsyncSession = Depends(get_session),
    attendance_service: AttendanceService = Depends(get_attendance_service),
) -> AttendanceRead:
    attendance = await attendance_service.get_attendance(session, attendance_id)

    if not attendance:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Attendance with id {attendance_id} not found",
        )

    return AttendanceRead.model_validate(attendance)


@router.get("/", response_model=list[AttendanceRead])
async def get_attendance_list(
    user_id: int | None = None,
    event_instance_id: UUID | None = None,
    session: AsyncSession = Depends(get_session),
    attendance_service: AttendanceService = Depends(get_attendance_service),
) -> list[AttendanceRead]:
    attendance_records = await attendance_service.get_attendance_list(
        session,
        user_id,
        event_instance_id,
    )
    return [AttendanceRead.model_validate(attendance) for attendance in attendance_records]


@router.post("/", response_model=AttendanceRead, status_code=status.HTTP_201_CREATED)
async def create_attendance(
    attendance: AttendanceCreate,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
    attendance_service: AttendanceService = Depends(get_attendance_service),
) -> AttendanceRead:
    """Create a new attendance record. If it shows the person attended, revokes their
    no-show strike for the event."""
    try:
        created_attendance = await attendance_service.create_attendance(
            session, attendance, created_by=admin.id
        )
        return AttendanceRead.model_validate(created_attendance)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        ) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e


@router.delete("/{attendance_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_attendance(
    attendance_id: int,
    session: AsyncSession = Depends(get_session),
    attendance_service: AttendanceService = Depends(get_attendance_service),
) -> None:
    success = await attendance_service.delete_attendance(session, attendance_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Attendance with id {attendance_id} not found",
        )
