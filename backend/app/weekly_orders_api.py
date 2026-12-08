"""Portal admins answer the weekly orders "branch did not order" email.

GET  /api/v1/weekly-orders/missing-branches?week=YYYY-MM-DD  branches without an order in the last attempt
PUT  /api/v1/weekly-orders/missing-branches  {week, branches, skip}: skip=true confirms the branches are
     not ordering this week (the next cron run imports without them); skip=false waits for them again.
Changes are allowed only for the current delivery week while it is pending, Wednesday-Saturday (Bangkok).
"""

import logging
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.jobs.pos_weekly_order_job import BANGKOK, RUN_WEEKDAYS, delivery_week_start
from app.portal_auth import require_permission
from app.repositories.weekly_orders_repository import WeeklyOrderRunsRepository

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/weekly-orders/missing-branches", tags=["weekly-orders"])


def get_runs(request: Request) -> WeeklyOrderRunsRepository:
    request.state.weekly_admin = require_permission(request, admin=True)
    from app.db import mysql_client

    runs = WeeklyOrderRunsRepository(mysql_client)
    runs.ensure_table()
    return runs


Runs = Annotated[WeeklyOrderRunsRepository, Depends(get_runs)]


class SkipIn(BaseModel):
    week: date
    branches: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=25)]] = Field(
        min_length=1, max_length=100)
    skip: bool


def _now() -> datetime:
    return datetime.now(BANGKOK)


def _blocked_reason(runs: WeeklyOrderRunsRepository, week: date, now: datetime) -> str | None:
    if now.weekday() not in RUN_WEEKDAYS:
        return "ยืนยันได้เฉพาะวันพุธ–เสาร์"
    if week != delivery_week_start(now.date()):
        return "ยืนยันได้เฉพาะสัปดาห์จัดส่งปัจจุบัน"
    status = runs.status(week)
    if status in ("imported", "completed"):
        return "สัปดาห์นี้นำเข้าข้อมูลแล้ว"
    if status == "failed":
        return ("สัปดาห์นี้หมดรอบดึงข้อมูลอัตโนมัติแล้ว กรุณารัน "
                "python -m app.jobs.pos_weekly_order_job --force")
    return None


def _time(value: datetime | None) -> str | None:
    return value.replace(tzinfo=BANGKOK).isoformat() if value else None


def _state(runs: WeeklyOrderRunsRepository, week: date) -> dict:
    reason = _blocked_reason(runs, week, _now())
    return {
        "week": week.isoformat(), "status": runs.status(week), "can_change": reason is None, "reason": reason,
        "branches": [{"branch": row["branch"], "detected_at": _time(row["detected_at"]),
                      "skipped_by": row["skipped_by"], "skipped_at": _time(row["skipped_at"])}
                     for row in runs.missing_branches(week)],
    }


@router.get("")
def missing_branches(runs: Runs, response: Response, week: Annotated[date | None, Query()] = None):
    response.headers["Cache-Control"] = "no-store"
    return _state(runs, week or delivery_week_start(_now().date()))


@router.put("")
def set_skipped(data: SkipIn, runs: Runs, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    now = _now()
    reason = _blocked_reason(runs, data.week, now)
    if reason:
        raise HTTPException(409, reason)
    known = {row["branch"] for row in runs.missing_branches(data.week)}
    unknown = sorted(set(data.branches) - known)
    if unknown:
        raise HTTPException(422, "สาขาไม่อยู่ในรายการที่ยังไม่สั่ง: " + ", ".join(unknown))
    username = request.state.weekly_admin["username"]
    runs.set_skipped(data.week, sorted(set(data.branches)), username if data.skip else None,
                     now.replace(tzinfo=None))
    logger.info("Weekly order branches %s week=%s branches=%s by=%s",
                "skipped" if data.skip else "waiting", data.week, sorted(set(data.branches)), username)
    return _state(runs, data.week)
