"""How much JSON a client may store in one value. The limits are far over what the apps write:
the largest timetable any student has is under 300 characters."""

from __future__ import annotations

import json
from typing import Annotated

from pydantic import AfterValidator, Field


def _within(characters: int) -> AfterValidator:
    def check(value):
        if len(json.dumps(value)) > characters:
            raise ValueError("value is too large")
        return value

    return AfterValidator(check)


# A student subscribed to every club has about 17,000.
SettingsJson = Annotated[dict, _within(100_000)]
CourseJson = Annotated[dict | list, _within(20_000)]
CourseMap = Annotated[dict, _within(20_000)]
# iOS sends a course's teachers as one text.
Instructors = Annotated[list[Annotated[str, Field(max_length=512)]], Field(max_length=50)]
