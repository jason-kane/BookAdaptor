"""What hosted requests cost. One row per request, kept even if its story is deleted."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select, text

from artifact_editor.db import session_scope

from .models import ModelCall
from .providers import HostedError

_LOCK = 0x53544F5259  # "STORY": one spending decision at a time.


def _month_start():
    return datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _spent(db):
    return db.scalar(select(func.coalesce(func.sum(ModelCall.cost_usd), 0)).where(
        ModelCall.created_at >= _month_start()))


def month_total():
    """US dollars spent or set aside this calendar month (UTC)."""
    with session_scope() as db:
        return Decimal(_spent(db))


class Ledger:
    """Records the requests one job makes."""

    def __init__(self, job_id):
        self.job_id = UUID(str(job_id))

    def reserve(self, model, most, limit):
        with session_scope() as db:
            db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': _LOCK})
            if Decimal(_spent(db)) + Decimal(str(most)) > Decimal(str(limit)):
                raise HostedError(f'This month’s Hosted limit of ${limit:.2f} doesn’t leave room for this. '
                                  'Raise STORY_HOSTED_MONTHLY_LIMIT_USD or switch to Local.')
            call = ModelCall(job_id=self.job_id, model=model, cost_usd=Decimal(str(most)), basis='reserved')
            db.add(call)
            db.flush()
            return call.id

    def settle(self, call_id, prompt_tokens, completion_tokens, cost, basis):
        with session_scope() as db:
            call = db.get(ModelCall, call_id)
            call.prompt_tokens, call.completion_tokens = prompt_tokens, completion_tokens
            call.cost_usd, call.basis = Decimal(str(cost)), basis

    def release(self, call_id):
        """The request was never carried out, so it cost nothing."""
        with session_scope() as db:
            db.delete(db.get(ModelCall, call_id))
