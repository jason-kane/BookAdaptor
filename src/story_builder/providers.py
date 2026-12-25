"""Hosted text requests in the OpenAI-style chat format. OpenRouter is the default service.

Only ``story_worker`` calls this, and only it is given the key. The key is never
logged, stored, or put in an error message.
"""
from dataclasses import dataclass, field
import json
import logging
import math
import os
import time
from urllib.parse import urlsplit

import httpx

from . import intake

log = logging.getLogger(__name__)
KEY_NAME = 'STORY_HOSTED_API_KEY'
SETUP = f'Add {KEY_NAME} to the .env.story file, then start story_worker.'
ATTEMPTS = 3
LONGEST_WAIT = 30  # Seconds to honour a Retry-After before giving up.
RETRY = {408, 429, 500, 502, 503, 504, 524, 529}
UNCERTAIN = {408, 504, 524}  # The service may have done, and charged for, the work.
PROBLEMS = {
    400: 'The hosted service didn’t accept the request. Check the model name in .env.story.',
    401: f'The hosted service rejected the key. Check {KEY_NAME} in .env.story.',
    402: 'The hosted account is out of credit. Add credit, then try again.',
    403: 'The hosted service refused this request.',
    404: 'The hosted service has no provider for this model that meets the privacy, price, and format settings.',
    408: 'The hosted service took too long to answer. Try again.',
    413: 'This story is too long for the hosted model.',
    429: 'The hosted service is busy. Try again in a few minutes.',
    503: 'No hosted provider is available for this model right now. Try again later.',
}
UNAVAILABLE = 'The hosted service isn’t working right now. Try again later.'
_LIMITS = {'maxLength', 'minLength', 'maxItems', 'minItems'}


class HostedError(RuntimeError):
    """A failure whose text is safe and useful to show to the person."""


def _number(name, default, problems):
    raw = os.environ.get(name, '').strip()
    try:
        value = float(raw or default)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value < 0:
        problems.append(f'{name} must be a number that is zero or more.')
        return 0.0
    return value


@dataclass(frozen=True)
class Settings:
    key: str = field(repr=False)
    base_url: str
    model: str
    limit: float  # US dollars per calendar month (UTC).
    timeout: float
    reasoning: str
    prompt_price: float  # The most to pay, in US dollars per million tokens.
    completion_price: float
    problem: str = ''

    @classmethod
    def from_env(cls):
        def text(name, default=''):
            return os.environ.get(name, '').strip() or default
        problems = []
        key = text(KEY_NAME)
        found = cls(
            key=key, base_url=text('STORY_HOSTED_BASE_URL', 'https://openrouter.ai/api/v1').rstrip('/'),
            model=text('STORY_HOSTED_MODEL', 'z-ai/glm-5.3-flash'),
            limit=_number('STORY_HOSTED_MONTHLY_LIMIT_USD', 5, problems),
            timeout=_number('STORY_HOSTED_TIMEOUT_SECONDS', 180, problems) or 180.0,
            reasoning=text('STORY_HOSTED_REASONING', 'low'),
            prompt_price=_number('STORY_HOSTED_MAX_PROMPT_PRICE', 0.5, problems),
            completion_price=_number('STORY_HOSTED_MAX_COMPLETION_PRICE', 2, problems))
        if not key:
            problems.insert(0, f'{KEY_NAME} isn’t set. {SETUP}')
        elif not key.isascii() or any(character.isspace() for character in key):
            problems.insert(0, f'{KEY_NAME} has a character that can’t be part of a key. Check it in .env.story.')
        if not found._address_is_safe():
            problems.append('STORY_HOSTED_BASE_URL must be an https address.')
        return cls(**{**found.__dict__, 'problem': problems[0] if problems else ''})

    def _address_is_safe(self):
        """The key and the story are never sent over a plain connection to another machine."""
        try:
            address = urlsplit(self.base_url)
            return bool(address.hostname) and not address.username and (
                address.scheme == 'https'
                or address.scheme == 'http' and address.hostname in ('localhost', '127.0.0.1', '::1'))
        except ValueError:
            return False

    @property
    def host(self):
        try:
            return urlsplit(self.base_url).hostname or ''
        except ValueError:
            return ''

    def price(self, prompt_tokens, completion_tokens):
        return (prompt_tokens * self.prompt_price + completion_tokens * self.completion_price) / 1_000_000


def portable(schema):
    """Drop length limits, which some strict modes reject. ``intake`` checks them itself."""
    if isinstance(schema, dict):
        return {name: portable(value) for name, value in schema.items() if name not in _LIMITS}
    return [portable(value) for value in schema] if isinstance(schema, list) else schema


def request_body(settings, system, prompt, schema, name, max_tokens):
    body = {
        'model': settings.model, 'max_tokens': max_tokens, 'stream': False,
        'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}],
        'response_format': {'type': 'json_schema',
                            'json_schema': {'name': name, 'strict': True, 'schema': portable(schema)}},
    }
    if settings.host == 'openrouter.ai' or settings.host.endswith('.openrouter.ai'):
        body['provider'] = {'data_collection': 'deny', 'require_parameters': True,
                            'max_price': {'prompt': settings.prompt_price, 'completion': settings.completion_price}}
        # Thinking is billed as output, and the default model thinks as hard as it can unless told not to.
        body['reasoning'] = {'effort': settings.reasoning, 'exclude': True}
    return body


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def read_usage(settings, reply):
    """Return tokens, cost, and where the cost came from, or None if the service did not say."""
    usage = reply.get('usage')
    if not isinstance(usage, dict):
        return None
    prompt, completion, cost = _count(usage.get('prompt_tokens')), _count(usage.get('completion_tokens')), usage.get('cost')
    if isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0:
        return prompt, completion, cost, 'reported'
    if prompt is None or completion is None:
        return None
    return prompt, completion, settings.price(prompt, completion), 'estimated'


def _wait(reply, attempt):
    try:
        return max(0.0, float(reply.headers.get('Retry-After', '')))
    except (ValueError, AttributeError):
        return 2.0 ** (attempt + 1)


def _error_code(reply):
    """OpenRouter can report a failure inside a 200 reply, beside the partial answer."""
    choices = reply.get('choices')
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    error = reply.get('error') or first.get('error')
    if not error:
        return None
    try:
        return int(error.get('code'))
    except (AttributeError, TypeError, ValueError):
        return 502


def _answer(reply):
    try:
        choice = reply['choices'][0]
        content = choice['message']['content']
    except (KeyError, IndexError, TypeError) as error:
        raise intake.BadResult('The hosted reply had no answer in it.') from error
    if choice.get('finish_reason') == 'length':
        raise intake.BadResult('The hosted answer was cut off.')
    if not isinstance(content, str) or not content.strip():
        raise intake.BadResult('The hosted answer was empty.')
    return content


def complete(settings, ledger, system, prompt, schema, name, max_tokens, *, cancelled, http=None, sleep=time.sleep):
    """Ask once and return the answer text, trying again only when the service is briefly unavailable.

    ``ledger`` sets aside the most a request can cost before it is sent. If the
    outcome is never learned, that amount stays counted against the month.
    """
    if settings.problem:
        raise HostedError(settings.problem)
    body = request_body(settings, system, prompt, schema, name, max_tokens)
    # A token is never shorter than a byte and is usually about four, so half the bytes is a safe count.
    most = settings.price(len(json.dumps(body, ensure_ascii=False).encode()) // 2, max_tokens)
    own = http is None
    http = http or httpx.Client(follow_redirects=False, timeout=httpx.Timeout(settings.timeout, connect=10))
    try:
        for attempt in range(ATTEMPTS):
            cancelled()
            call = ledger.reserve(settings.model, most, settings.limit)
            response = None
            try:
                response = http.post(f'{settings.base_url}/chat/completions', json=body,
                                     headers={'Authorization': f'Bearer {settings.key}'})
                code = response.status_code
            except (httpx.ConnectError, httpx.ConnectTimeout):
                ledger.release(call)
                code = 503
            except httpx.TimeoutException:
                code = 408
            except httpx.HTTPError:
                code = 504  # The connection broke after sending, so it may still have been charged.
            else:
                if code == 200:
                    try:
                        reply = response.json()
                        if not isinstance(reply, dict):
                            raise ValueError
                    except ValueError as error:
                        raise intake.BadResult('The hosted reply was not JSON.') from error
                    usage = read_usage(settings, reply)
                    if usage:
                        ledger.settle(call, *usage)
                    code = _error_code(reply)
                    if code is None:
                        return _answer(reply)
                elif code not in UNCERTAIN:
                    ledger.release(call)
            # The reply's own text is not logged: it can repeat the story.
            log.warning('Hosted text request failed with %s (attempt %s)', code, attempt + 1)
            wait = _wait(response, attempt)
            if code not in RETRY or attempt == ATTEMPTS - 1 or wait > LONGEST_WAIT:
                raise HostedError(PROBLEMS.get(code) or UNAVAILABLE)
            sleep(wait)
    finally:
        if own:
            http.close()
