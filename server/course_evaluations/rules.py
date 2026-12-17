"""The tables the apps read NTUST's course evaluation pages by, served as
`rules.json` holds them (docs/api-v4.md): what each page is known to hold,
and which forms one tap may fill with their best answers. The apps keep the
reading itself and a built-in copy of these tables for when the backend is
out of reach, so an edit here reaches them on their next fetch.

A change of what a field means, rather than what it lists, takes a new
`schema`: the apps ignore a document of a schema they do not know, one whose
`check_attributes` leaves out any attribute their built-in copy checks, and
one that gives an option set that copy knows, in any order, another best answer
(`server/tests/fixtures/course_evaluation_rules_built_in.json`). What makes
a post count as refused for its captcha stays in the apps: a post read that
way is sent again."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

SCHEMA = 1
PATH = Path(__file__).with_name("rules.json")

Text = Annotated[str, StringConstraints(min_length=1)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ListRules(_Strict):
    # The apps' four sections, in page order, per language. The apps read sections and columns by
    # position, so a page that moves one needs an app release, not another entry here.
    headings: list[Annotated[list[Text], Field(min_length=4, max_length=4)]] = Field(min_length=1)
    # The list's nine columns per language; the last has no title.
    headers: list[Annotated[list[str], Field(min_length=9, max_length=9)]] = Field(min_length=1)
    withdrawn_notes: list[Text]


class BestOption(_Strict):
    options: list[Text] = Field(min_length=2)
    best: Text

    @model_validator(mode="after")
    def _best_is_offered(self) -> BestOption:
        if self.best not in self.options:
            raise ValueError(f"{self.best!r} is not one of {self.options}")
        return self


class BestChecks(_Strict):
    options: list[Text] = Field(min_length=2)
    checked: list[Text] = Field(min_length=1)

    @model_validator(mode="after")
    def _checked_are_offered(self) -> BestChecks:
        if not set(self.checked) <= set(self.options):
            raise ValueError(f"{self.checked} are not all among {self.options}")
        return self


class FormRules(_Strict):
    scripts: list[Text]
    inline_scripts: list[Text]
    check_attributes: list[Text] = Field(min_length=1)
    form_keys: list[Text] = Field(min_length=1)
    hidden_keys: list[Text] = Field(min_length=1)
    # Each term's layouts, as question type and `TitleNo.QuestionNo`; the apps
    # fill no form of a term without any in one tap.
    layouts: dict[Literal["final", "midterm"], list[Text]]
    # Notices, and each question's title with the options it shows, in each
    # language the school serves them in. The apps answer a listed question
    # with its scale's best option, so a question whose best answer is another
    # stays out.
    notices: list[Text]
    questions: dict[Text, list[Text]]
    best_options: list[BestOption]
    best_checks: list[BestChecks]
    other_labels: list[Text]
    text_limit: int = Field(ge=1, le=10_000)

    @model_validator(mode="after")
    def _one_best_per_set(self) -> FormRules:
        for name, entries in (("best_options", self.best_options), ("best_checks", self.best_checks)):
            sets = [tuple(entry.options) for entry in entries]
            if len(set(sets)) != len(sets):
                raise ValueError(f"an option set is listed twice in {name}")
        # A scale may show in either order; the apps give it one answer in both.
        answers: dict[frozenset[str], object] = {}
        for entry in self.best_options:
            if answers.setdefault(frozenset(entry.options), entry.best) != entry.best:
                raise ValueError("an option set has two best options in best_options")
        checks: dict[frozenset[str], frozenset[str]] = {}
        for entry in self.best_checks:
            if checks.setdefault(frozenset(entry.options), frozenset(entry.checked)) != frozenset(entry.checked):
                raise ValueError("an option set has two answers in best_checks")
        if any(set(entry.checked) & set(self.other_labels) for entry in self.best_checks):
            raise ValueError("best_checks checks an other option, which needs a reason")
        return self


class Rules(_Strict):
    schema_: int = Field(alias="schema")
    list_: ListRules = Field(alias="list")
    form: FormRules

    @model_validator(mode="after")
    def _known_schema(self) -> Rules:
        if self.schema_ != SCHEMA:
            raise ValueError(f"schema {self.schema_}, not {SCHEMA}")
        return self


def load(path: Path = PATH) -> tuple[bytes, str]:
    """The document as served and its ETag; raises on a document the apps
    could not read, so a bad edit stops the backend from starting."""
    body = path.read_bytes()
    Rules.model_validate_json(body)
    return body, f'"{hashlib.sha256(body).hexdigest()[:32]}"'


BODY, ETAG = load()
