"""StoryBuilder tables. They share the application metadata but reference no other tables.

The linked Library book is recorded by author and folder name here and by
``story_id`` in the book's config.json, never by a database foreign key: a
``books`` row does not exist until the book's first chapter is saved.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from artifact_editor.db.base import Base, Identity, Timestamps

STATES = ('missing', 'suggested', 'yours')
PLOT_KINDS = ('season', 'episode', 'both')
PLOT_SIZES = ('small', 'medium', 'large')
JOKE_PARTS = ('setup', 'whole', 'delivery', 'callback')
ACTIVE_JOB_STATES = ('queued', 'running')
PROVIDERS = ('local', 'hosted')
JOB_KINDS = ('sort_intake', 'suggest', 'plan_season', 'plan_part', 'summary', 'check')


def one_of(column, values, *, nullable=False):
    allowed = ', '.join(f"'{value}'" for value in values)
    return f'{column} IN ({allowed})' + (f' OR {column} IS NULL' if nullable else '')


class Story(Identity, Timestamps, Base):
    __tablename__ = 'stories'
    title: Mapped[str] = mapped_column(Text)
    working_title: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text('false'))
    intake_text: Mapped[str] = mapped_column(Text)  # Exactly what the person brought; never rewritten.
    book_author: Mapped[str] = mapped_column(Text)
    book_title: Mapped[str] = mapped_column(Text)
    template: Mapped[str] = mapped_column(Text, default='classic', server_default='classic')
    template_version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    # The template's definition as it was when this story was started. ``catalog.of`` turns it into a shape.
    structure: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    entries: Mapped[list[StoryEntry]] = relationship(order_by='StoryEntry.position', cascade='all, delete-orphan',
                                                     passive_deletes=True)
    beats: Mapped[list[StoryBeat]] = relationship(order_by='StoryBeat.position', cascade='all, delete-orphan',
                                                  passive_deletes=True)
    chapters: Mapped[list[StoryChapter]] = relationship(order_by='StoryChapter.number', cascade='all, delete-orphan',
                                                        passive_deletes=True)
    questions: Mapped[list[StoryQuestion]] = relationship(order_by='StoryQuestion.position',
                                                          cascade='all, delete-orphan', passive_deletes=True)
    runs: Mapped[list[DraftRun]] = relationship(order_by='DraftRun.created_at', cascade='all, delete-orphan',
                                                passive_deletes=True)
    jobs: Mapped[list[StoryJob]] = relationship(order_by='StoryJob.created_at', cascade='all, delete-orphan',
                                                passive_deletes=True)


class Owned:
    """A value with its state and, separately, who wrote it.

    Keeping a suggestion makes it ``yours`` while ``origin`` stays ``ai``.
    ``revision`` rises on every change, so a model result can be recognised as stale.
    """
    value: Mapped[str] = mapped_column(Text, default='', server_default='')
    state: Mapped[str] = mapped_column(Text, default='missing', server_default='missing')
    origin: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default='0')


def owned_checks():
    return (CheckConstraint(one_of('state', STATES), name='state'),
            CheckConstraint(one_of('origin', ('person', 'ai'), nullable=True), name='origin'))


class StoryEntry(Identity, Timestamps, Owned, Base):
    __tablename__ = 'story_entries'
    __table_args__ = (
        *owned_checks(),
        CheckConstraint(one_of('name_state', STATES), name='name_state'),
        CheckConstraint(one_of('name_origin', ('person', 'ai'), nullable=True), name='name_origin'),
        UniqueConstraint('story_id', 'slot'),
    )
    story_id: Mapped[UUID] = mapped_column(ForeignKey('stories.id', ondelete='CASCADE'), index=True)
    section: Mapped[str] = mapped_column(Text)  # A section of the story's template, or "part" for a slot every part has.
    slot: Mapped[str | None] = mapped_column(Text)  # Null for entries the person adds freely.
    position: Mapped[int] = mapped_column(Integer)
    # A name the model made up can sit beside a description the person wrote.
    name: Mapped[str] = mapped_column(Text, default='', server_default='')
    name_state: Mapped[str] = mapped_column(Text, default='missing', server_default='missing')
    name_origin: Mapped[str | None] = mapped_column(Text)
    # For a setup, ``value`` is what is planted and this is what it turns out to mean. For a joke, how it is delivered.
    payoff: Mapped[str] = mapped_column(Text, default='', server_default='')
    planted_in: Mapped[int | None] = mapped_column(Integer)
    pays_off_in: Mapped[int | None] = mapped_column(Integer)
    # Only for a character: the person's own sample lines, one to a line. The AI never writes here.
    lines: Mapped[str] = mapped_column(Text, default='', server_default='')
    # Only for a joke: it is a rule, so it happens every time and not only in the scenes it is linked to.
    always: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text('false'))

    @property
    def ref(self):
        return f'entry:{self.slot or self.id}'


class StoryBeat(Identity, Timestamps, Owned, Base):
    __tablename__ = 'story_beats'
    __table_args__ = (
        *owned_checks(),
        CheckConstraint(one_of('told_from_state', STATES), name='told_from_state'),
        CheckConstraint(one_of('told_from_origin', ('person', 'ai'), nullable=True), name='told_from_origin'),
        CheckConstraint(one_of('gag_state', STATES), name='gag_state'),
        CheckConstraint(one_of('gag_origin', ('person', 'ai'), nullable=True), name='gag_origin'),
        CheckConstraint('chapter > 0', name='chapter'),
        CheckConstraint('target_words > 0', name='target_words_positive'),
        UniqueConstraint('story_id', 'key'),
    )
    story_id: Mapped[UUID] = mapped_column(ForeignKey('stories.id', ondelete='CASCADE'), index=True)
    key: Mapped[str] = mapped_column(Text)
    chapter: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer)
    target_words: Mapped[int] = mapped_column(Integer)
    # Whose perspective it is told from, with its own state. Empty means the season's way of telling it.
    told_from: Mapped[str] = mapped_column(Text, default='', server_default='')
    told_from_state: Mapped[str] = mapped_column(Text, default='missing', server_default='missing')
    told_from_origin: Mapped[str | None] = mapped_column(Text)
    # Something funny to see, in a comedy. It goes into the prose, which is what the pictures are made from.
    gag: Mapped[str] = mapped_column(Text, default='', server_default='')
    gag_state: Mapped[str] = mapped_column(Text, default='missing', server_default='missing')
    gag_origin: Mapped[str | None] = mapped_column(Text)
    book_text_hash: Mapped[str | None] = mapped_column(Text)  # This beat's passage when last seen in the book.
    links: Mapped[list[StoryBeatEntry]] = relationship(cascade='all, delete-orphan', passive_deletes=True,
                                                       lazy='selectin')
    drafts: Mapped[list[Draft]] = relationship(order_by='Draft.number', cascade='all, delete-orphan',
                                               passive_deletes=True, lazy='selectin')
    plot: Mapped[list[PlotBeat]] = relationship(order_by='PlotBeat.position', cascade='all, delete-orphan',
                                                passive_deletes=True, lazy='selectin')

    @property
    def ref(self):
        return f'beat:{self.key}'


class StoryBeatEntry(Base):
    """Which characters, world notes, and threads a beat uses, and which part it has in a running joke."""
    __tablename__ = 'story_beat_entries'
    __table_args__ = (CheckConstraint(one_of('part', JOKE_PARTS, nullable=True), name='part'),
                      CheckConstraint(one_of('state', STATES[1:]), name='state'))
    beat_id: Mapped[UUID] = mapped_column(ForeignKey('story_beats.id', ondelete='CASCADE'), primary_key=True)
    entry_id: Mapped[UUID] = mapped_column(ForeignKey('story_entries.id', ondelete='CASCADE'), primary_key=True,
                                           index=True)
    # Only for a joke: its part here, and how.
    part: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text, default='', server_default='')
    state: Mapped[str] = mapped_column(Text, default='yours', server_default='yours')


class PlotBeat(Identity, Timestamps, Owned, Base):
    """One thing that happens in a scene and changes something. Only used to measure how full an episode is."""
    __tablename__ = 'story_plot_beats'
    __table_args__ = (*owned_checks(), CheckConstraint(one_of('kind', PLOT_KINDS), name='kind'),
                      CheckConstraint(one_of('size', PLOT_SIZES), name='size'))
    beat_id: Mapped[UUID] = mapped_column(ForeignKey('story_beats.id', ondelete='CASCADE'), index=True)
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text)  # Which plot it moves: the season's, the episode's own, or both.
    size: Mapped[str] = mapped_column(Text)
    outline_hash: Mapped[str] = mapped_column(Text)  # The scene's outline when this was last known to fit it.


class StoryChapter(Identity, Timestamps, Base):
    """The link to one book chapter, and its text as StoryBuilder last saw it.

    A later hash that differs means the text was changed on the book side.
    """
    __tablename__ = 'story_chapters'
    __table_args__ = (UniqueConstraint('story_id', 'number'),
                      CheckConstraint('number > 0', name='number'))
    story_id: Mapped[UUID] = mapped_column(ForeignKey('stories.id', ondelete='CASCADE'), index=True)
    number: Mapped[int] = mapped_column(Integer)
    book_text_hash: Mapped[str | None] = mapped_column(Text)
    book_text_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The draft that was summed up and the one that was checked. A different draft now means doing it again.
    summary_text_hash: Mapped[str | None] = mapped_column(Text)
    checked_text_hash: Mapped[str | None] = mapped_column(Text)
    checked_by: Mapped[str | None] = mapped_column(Text)  # person or ai
    problems: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class StoryQuestion(Identity, Timestamps, Base):
    """One outcome of asking a question, or a contradiction waiting to be settled.

    Gaps and echoes are worked out from the story itself, so a row is written
    only when one is answered, skipped, or handed over. A contradiction is
    stored when it is found and has no outcome until the person settles it.
    """
    __tablename__ = 'story_questions'
    __table_args__ = (
        CheckConstraint(one_of('kind', ('gap', 'mirror', 'contradiction')), name='kind'),
        CheckConstraint(one_of('outcome', ('answered', 'skipped', 'handed_over'), nullable=True), name='outcome'),
        UniqueConstraint('story_id', 'position'),
    )
    story_id: Mapped[UUID] = mapped_column(ForeignKey('stories.id', ondelete='CASCADE'), index=True)
    position: Mapped[int] = mapped_column(Integer)
    key: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(Text)
    prompt: Mapped[str] = mapped_column(Text, default='', server_default='')
    outcome: Mapped[str | None] = mapped_column(Text)
    answer: Mapped[str | None] = mapped_column(Text)
    proposal: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[str | None] = mapped_column(Text)


class StoryJob(Identity, Timestamps, Base):
    __tablename__ = 'story_jobs'
    __table_args__ = (
        CheckConstraint(one_of('kind', JOB_KINDS), name='kind'),
        CheckConstraint(one_of('state', (*ACTIVE_JOB_STATES, 'complete', 'failed', 'cancelled', 'discarded')),
                        name='state'),
        CheckConstraint(one_of('provider', PROVIDERS), name='provider'),
        # Asking twice while a job is waiting returns the same job.
        Index('uq_story_jobs_active', 'story_id', 'kind', 'target', unique=True,
              postgresql_where=text("state IN ('queued', 'running')")),
    )
    story_id: Mapped[UUID] = mapped_column(ForeignKey('stories.id', ondelete='CASCADE'), index=True)
    kind: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(Text, default='', server_default='')
    state: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    revisions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    message: Mapped[str] = mapped_column(Text, default='', server_default='')
    worker: Mapped[str | None] = mapped_column(Text)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    provider: Mapped[str] = mapped_column(Text, default='local', server_default='local')
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    calls: Mapped[list[ModelCall]] = relationship(
        primaryjoin='foreign(ModelCall.job_id) == StoryJob.id', order_by='ModelCall.created_at', viewonly=True)


class Draft(Identity, Timestamps, Base):
    """One version of a beat's prose or script. The highest number is current.

    Versions are never changed, except that the person's edits to a script, one line at a time, share a version for a while.
    """
    __tablename__ = 'story_drafts'
    __table_args__ = (CheckConstraint(one_of('origin', ('person', 'ai')), name='origin'),
                      UniqueConstraint('beat_id', 'number'))
    beat_id: Mapped[UUID] = mapped_column(ForeignKey('story_beats.id', ondelete='CASCADE'))
    number: Mapped[int] = mapped_column(Integer)
    origin: Mapped[str] = mapped_column(Text)
    invented: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    plan_revision: Mapped[int] = mapped_column(Integer)  # The beat's revision this was written from.
    script: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # A film script. ``text`` is then a plain copy to read.
    text: Mapped[str] = mapped_column(Text)  # Last, because it hides sqlalchemy's text() below it.


class DraftRun(Identity, Timestamps, Base):
    """A request to draft one passage, one chapter, or the whole story, a passage at a time."""
    __tablename__ = 'story_draft_runs'
    __table_args__ = (
        CheckConstraint(one_of('provider', PROVIDERS), name='provider'),
        CheckConstraint(one_of('state', (*ACTIVE_JOB_STATES, 'complete', 'failed', 'cancelled')), name='state'),
        Index('uq_story_draft_runs_active', 'story_id', unique=True,
              postgresql_where=text("state IN ('queued', 'running')")),
    )
    story_id: Mapped[UUID] = mapped_column(ForeignKey('stories.id', ondelete='CASCADE'), index=True)
    scope: Mapped[str] = mapped_column(Text)  # all, chapter:<number>, parts:<first>-<last>, again:<number>, or beat:<key>
    provider: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, default='queued', server_default='queued')
    current: Mapped[str] = mapped_column(Text, default='', server_default='')
    message: Mapped[str] = mapped_column(Text, default='', server_default='')
    worker: Mapped[str | None] = mapped_column(Text)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    calls: Mapped[list[ModelCall]] = relationship(
        primaryjoin='foreign(ModelCall.job_id) == DraftRun.id', order_by='ModelCall.created_at', viewonly=True)


class ModelCall(Identity, Timestamps, Base):
    """One request to a hosted service and its cost in US dollars.

    ``job_id`` is not a foreign key, so deleting a story leaves the month's total
    as it was. ``reserved`` is the most the request could cost, and stays if the
    outcome was never learned.
    """
    __tablename__ = 'story_model_calls'
    __table_args__ = (
        CheckConstraint(one_of('basis', ('reserved', 'estimated', 'reported')), name='basis'),
        CheckConstraint('cost_usd >= 0', name='cost_not_negative'),
        Index('ix_story_model_calls_created_at', 'created_at'),
    )
    job_id: Mapped[UUID] = mapped_column(index=True)
    model: Mapped[str] = mapped_column(Text)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(14, 8))
    basis: Mapped[str] = mapped_column(Text)


class StorySetting(Base):
    """Choices that apply to every story."""
    __tablename__ = 'story_settings'
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text)
