"""Moodle sync management endpoints for the admin portal.

Split from one 724-line module. Each submodule owns a router prefixed
/api/moodle; this file mounts them in the original registration order.
"""

from fastapi import APIRouter

from . import jobs, manual_tests, push, status

router = APIRouter()
router.include_router(status.router)
router.include_router(jobs.router)
router.include_router(push.router)
router.include_router(manual_tests.router)
