from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.anti_bot import verify as verify_anti_bot
from domainsmanager_api.dependencies import (
    CurrentUserDependency,
    TaskServiceDependency,
    get_session,
)
from domainsmanager_api.schemas.tasks import (
    DomainCheckPageResponse,
    DomainCheckRawResponse,
    DomainCheckResponse,
    RefreshDomainRequest,
    RefreshTaskPageResponse,
    RefreshTaskResponse,
    TaskErrorResponse,
    TaskResultResponse,
)
from domainsmanager_application.domains import DomainError
from domainsmanager_application.tasks import (
    DomainCheckRecord,
    IdempotencyConflictError,
    RawResponseUnavailableError,
    RefreshTaskRecord,
    TaskError,
    TaskNotFoundError,
)

router = APIRouter(tags=["Domains", "Tasks"])


def task_response(task: RefreshTaskRecord) -> RefreshTaskResponse:
    error = None
    if task.error_code is not None:
        error = TaskErrorResponse(
            code=task.error_code,
            message=task.error_message or "task failed",
        )
    result = None
    if task.result_code is not None:
        result = TaskResultResponse(
            code=task.result_code,
            message=task.result_message,
            source_check_id=task.source_check_id,
            fresh_until=task.fresh_until,
        )
    return RefreshTaskResponse(
        id=task.id,
        status=task.status,
        domain_id=task.domain_id,
        domain_name=task.domain_name,
        check_id=task.check_id,
        error=error,
        result=result,
        created_at=task.created_at,
        started_at=task.started_at,
        completed_at=task.completed_at,
        updated_at=task.updated_at,
    )


def check_response(check: DomainCheckRecord) -> DomainCheckResponse:
    protocol = check.protocol if check.protocol in {"rdap", "whois"} else None
    return DomainCheckResponse(
        id=check.id,
        domain_id=check.domain_id,
        checked_at=check.checked_at,
        duration_ms=check.duration_ms,
        outcome=check.outcome,
        error_code=check.error_code,
        error_message=check.error_message,
        protocol=protocol,
        source=check.source,
        snapshot=check.snapshot,
        changed_fields=check.changed_fields,
        is_stale=check.is_stale,
        has_raw_response=check.has_raw_response,
        created_at=check.created_at,
    )


def raise_task_error(error: DomainError | TaskError) -> None:
    if isinstance(error, (TaskNotFoundError, RawResponseUnavailableError)):
        status_code = 404
    elif isinstance(error, DomainError):
        status_code = 404 if error.code == "not_found" else 422
    elif isinstance(error, IdempotencyConflictError):
        status_code = 409
    else:
        status_code = 422
    raise HTTPException(
        status_code=status_code,
        detail={"code": error.code, "message": str(error)},
    ) from error


@router.post(
    "/domains/{domain_id}/refresh",
    response_model=RefreshTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="refreshDomain",
    name="refreshDomain",
)
async def refresh_domain(
    domain_id: UUID,
    body: RefreshDomainRequest,
    request: Request,
    response: Response,
    current: CurrentUserDependency,
    tasks: TaskServiceDependency,
    session: Annotated[AsyncSession, Depends(get_session)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RefreshTaskResponse:
    await verify_anti_bot(
        request,
        session,
        "refresh_domain",
        turnstile_token=body.turnstile_token,
    )
    if idempotency_key is None or not 8 <= len(idempotency_key) <= 128:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "validation_error",
                "message": "Idempotency-Key must be 8 to 128 characters",
            },
        )
    try:
        task = await tasks.enqueue(
            current.user.id,
            domain_id,
            force_refresh=body.force_refresh,
            idempotency_key=idempotency_key,
        )
    except (DomainError, TaskError) as error:
        raise_task_error(error)
    response.headers["Location"] = str(request.url_for("getTask", task_id=task.id))
    return task_response(task)


@router.get(
    "/tasks",
    response_model=RefreshTaskPageResponse,
    operation_id="listTasks",
)
async def list_tasks(
    current: CurrentUserDependency,
    tasks: TaskServiceDependency,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    status: str | None = None,
) -> RefreshTaskPageResponse:
    tasks_page = await tasks.list(
        current.user.id, page=page, page_size=page_size, status=status
    )
    return RefreshTaskPageResponse(
        items=[task_response(task) for task in tasks_page.items],
        page=tasks_page.page,
        page_size=tasks_page.page_size,
        total=tasks_page.total,
    )


@router.get(
    "/tasks/{task_id}",
    response_model=RefreshTaskResponse,
    operation_id="getTask",
    name="getTask",
)
async def get_task(
    task_id: UUID,
    response: Response,
    current: CurrentUserDependency,
    tasks: TaskServiceDependency,
) -> RefreshTaskResponse:
    try:
        task = await tasks.get(current.user.id, task_id)
    except TaskError as error:
        raise_task_error(error)
    if task.status in {"queued", "running"}:
        response.headers["Retry-After"] = "2"
    return task_response(task)


@router.get(
    "/domains/{domain_id}/checks",
    response_model=DomainCheckPageResponse,
    operation_id="listDomainChecks",
)
async def list_domain_checks(
    domain_id: UUID,
    current: CurrentUserDependency,
    tasks: TaskServiceDependency,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    outcome: str | None = None,
    checked_from: datetime | None = None,
    checked_to: datetime | None = None,
) -> DomainCheckPageResponse:
    # 统一将无时区查询时间按 UTC 规范化，避免混传 naive/aware 时区触发 TypeError (HTTP 500)。
    if checked_from is not None:
        checked_from = (
            checked_from.replace(tzinfo=UTC)
            if checked_from.tzinfo is None
            else checked_from.astimezone(UTC)
        )
    if checked_to is not None:
        checked_to = (
            checked_to.replace(tzinfo=UTC)
            if checked_to.tzinfo is None
            else checked_to.astimezone(UTC)
        )
    if (
        checked_from is not None
        and checked_to is not None
        and checked_from > checked_to
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "validation_error",
                "message": "checked_from must not be after checked_to",
            },
        )
    try:
        checks = await tasks.list_checks(
            current.user.id,
            domain_id,
            page=page,
            page_size=page_size,
            outcome=outcome,
            checked_from=checked_from,
            checked_to=checked_to,
        )
    except (DomainError, TaskError) as error:
        raise_task_error(error)
    return DomainCheckPageResponse(
        items=[check_response(check) for check in checks.items],
        page=checks.page,
        page_size=checks.page_size,
        total=checks.total,
    )


@router.get(
    "/domains/{domain_id}/checks/{check_id}",
    response_model=DomainCheckResponse,
    operation_id="getDomainCheck",
)
async def get_domain_check(
    domain_id: UUID,
    check_id: UUID,
    current: CurrentUserDependency,
    tasks: TaskServiceDependency,
) -> DomainCheckResponse:
    try:
        check = await tasks.get_check(current.user.id, domain_id, check_id)
    except (DomainError, TaskError) as error:
        raise_task_error(error)
    return check_response(check)


@router.get(
    "/domains/{domain_id}/checks/{check_id}/raw-response",
    response_model=DomainCheckRawResponse,
    operation_id="getDomainCheckRawResponse",
)
async def get_domain_check_raw_response(
    domain_id: UUID,
    check_id: UUID,
    response: Response,
    current: CurrentUserDependency,
    tasks: TaskServiceDependency,
) -> DomainCheckRawResponse:
    try:
        raw = await tasks.get_check_raw_response(current.user.id, domain_id, check_id)
    except (DomainError, TaskError) as error:
        raise_task_error(error)
    # 单条检查记录关联的注册局原始报文不可变，允许浏览器私有缓存以减少重复解压与传输。
    response.headers["Cache-Control"] = "private, max-age=300"
    protocol = "rdap" if raw.protocol == "rdap" else "whois"
    return DomainCheckRawResponse(
        protocol=protocol,
        endpoint=raw.endpoint,
        fetched_at=raw.fetched_at,
        status_code=raw.status_code,
        content_type=raw.content_type,
        body=raw.body,
    )
