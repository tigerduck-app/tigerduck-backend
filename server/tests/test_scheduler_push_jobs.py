"""The push jobs a worker with a push pipeline schedules."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import async_sessionmaker

from server.push.apns_client import RecordingSender
from server.push.fcm_client import RecordingFcmSender
from server.push.pipeline import PushPipelineWorker
from server.push.router import PushRouter
from server.scheduler.runtime import build_scheduler


def test_class_reminders_are_no_longer_scanned_for(test_settings):
    router = PushRouter(apple=RecordingSender(), android=RecordingFcmSender())
    scheduler = build_scheduler(
        async_sessionmaker(),
        router,
        test_settings,
        llm=object(),
        push_worker=PushPipelineWorker(
            session_factory=async_sessionmaker(),
            settings=test_settings,
            router=router,
            worker_id="w",
        ),
    )

    ids = {job.id for job in scheduler.get_jobs()}
    assert {"push_pipeline_tick", "assignment_reminder_scan"} <= ids
    assert "course_reminder_scan" not in ids
