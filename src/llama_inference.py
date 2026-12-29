"""OpenAI-compatible clients for vision and long-context Llama GPU providers."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from contextlib import suppress
import asyncio
import base64
import logging
import mimetypes
import os
from pathlib import Path
from typing import Any, Mapping

import httpx

DEFAULT_MAX_PARALLEL_REQUESTS = 3
REQUEST_TIMEOUT_SECONDS = 1_200
MODEL_NAME = "Qwen3.5-9B"
log = logging.getLogger(__name__)
request_cancelled = ContextVar("llama_request_cancelled", default=None)


def _api_url(service="llama") -> str:
    if service == "llama_context":
        return os.environ.get("LLAMA_CONTEXT_API_URL", "http://llama_context:8080").rstrip("/")
    return os.environ.get("LLAMA_API_URL", "http://llama:8080").rstrip("/")


def _model_name(service):
    if service == "llama_context":
        return os.environ.get("LLAMA_CONTEXT_MODEL_NAME", MODEL_NAME)
    return vision_model_name()


def vision_model_name() -> str:
    """The alias the vision Llama service was started with (LLAMA_VISION_MODEL_NAME)."""
    return os.environ.get("LLAMA_VISION_MODEL_NAME") or MODEL_NAME


def _thinking_options(budget):
    if budget is None:
        return {}
    budget = int(budget)
    if budget == 0:
        # llama.cpp applies the embedded model template and extracts its own
        # thought delimiters (including Gemma's channel tags).
        return {"reasoning_effort": "none", "reasoning_format": "deepseek",
                "chat_template_kwargs": {"enable_thinking": False}}
    return {"thinking_budget_tokens": budget}


def _resolve_service(image_path=None, service=None):
    from gpu_service import current_gpu_service
    if service is None:
        active = current_gpu_service()
        service = "llama" if image_path is not None else (
            active if active in ("llama", "llama_context") else "llama_context")
    if service not in ("llama", "llama_context"):
        raise ValueError("Choose the vision or context Llama provider")
    if image_path is not None and service != "llama":
        raise ValueError("Image requests require the vision Llama provider")
    return service


def _image_data_url(path: str | Path) -> str:
    image_path = Path(path)
    mime_type = mimetypes.guess_type(image_path.name)[0] or "image/png"
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _reference_data_url(path: str | Path, longest: int = 640) -> str:
    """A small copy of a picture that is only there to compare with."""
    import io
    from PIL import Image

    with Image.open(path) as source:
        picture = source.convert("RGB")
    picture.thumbnail((longest, longest))
    copy = io.BytesIO()
    picture.save(copy, "PNG")
    return "data:image/png;base64," + base64.b64encode(copy.getvalue()).decode("ascii")


def _request(request: Mapping[str, Any]) -> str:
    prompt = request["prompt"]
    # Older illustration producers accidentally queued a one-element tuple,
    # which Redis JSON serialization turns into a one-element list.
    if isinstance(prompt, (list, tuple)) and len(prompt) == 1 and isinstance(prompt[0], str):
        log.warning("Unwrapping legacy one-element Llama prompt")
        prompt = prompt[0]
    if not isinstance(prompt, str):
        raise TypeError(
            f"Llama prompt must be a string, got {type(prompt).__name__}"
        )
    if not isinstance(request.get("system_prompt", ""), str):
        raise TypeError("Llama system_prompt must be a string")
    service = _resolve_service(request.get("image_path"), request.get("service", "llama"))
    content: str | list[dict[str, Any]] = prompt
    image_path = request.get("image_path")
    if image_path is not None:
        content = [
            {"type": "text", "text": prompt},
            {
                "type": "image_url",
                "image_url": {"url": _image_data_url(image_path)},
            },
        ]
        content += [{"type": "image_url", "image_url": {"url": _reference_data_url(path)}}
                    for path in request.get("reference_image_paths") or ()]
    payload = {
        "model": _model_name(service),
        "messages": [
            {
                "role": "system",
                "content": request.get(
                    "system_prompt", "Return only the requested result."
                ),
            },
            {"role": "user", "content": content},
        ],
        "temperature": float(request.get("temperature", 0)),
        "top_p": float(request.get("top_p", 1)),
        "max_tokens": int(request.get("max_tokens", 1024)),
    }
    if request.get("seed") is not None:
        payload["seed"] = int(request["seed"])
    payload.update(_thinking_options(request.get("thinking_budget_tokens")))
    if request.get("response_format") is not None:
        payload["response_format"] = request["response_format"]
    timeout = httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=15)
    cancelled = request_cancelled.get()
    url = f"{_api_url(service)}/v1/chat/completions"
    if cancelled is not None:
        response = _post_cancellable(url, payload, timeout, cancelled)
    else:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(url, json=payload)
    if response.is_error:
        # Keep the server's diagnostic in the GPU task traceback. The
        # status-only HTTPStatusError hides llama.cpp's useful failure
        # detail (for example, context or model execution errors).
        detail = " ".join(response.text.split())[:2000]
        if not detail:
            detail = "no response body"
        request_shape = (
            "image+text content array"
            if image_path is not None
            else "text-only string content"
        )
        raise RuntimeError(
            f"Llama API returned HTTP {response.status_code} for {request_shape}: "
            f"{detail}"
        )
    result = response.json()
    try:
        choice = result["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("Llama returned no chat-completion content") from exc
    if isinstance(content, list):
        content = "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    usage = result.get('usage') or {}
    log.info(
        "Llama token usage: input=%s output=%s total=%s max_output=%s finish_reason=%s response_preview=%r",
        usage.get('prompt_tokens', 'unknown'), usage.get('completion_tokens', 'unknown'),
        usage.get('total_tokens', 'unknown'), payload['max_tokens'], choice.get('finish_reason'),
        content[:80] if isinstance(content, str) else None,
    )
    if choice.get("finish_reason") == "length":
        log.warning(
            "Llama completion reached max_tokens=%s; response may be truncated",
            payload["max_tokens"],
        )
    if isinstance(content, str):
        if not content.strip():
            raise ValueError(
                "Llama returned an empty final response "
                f"(finish_reason={choice.get('finish_reason')}, max_tokens={payload['max_tokens']}); "
                "the output budget may have been consumed by reasoning"
            )
        return content
    raise ValueError("Llama returned an unsupported chat-completion content shape")


def _post_cancellable(url, payload, timeout, cancelled):
    """Close only this HTTP request on cancellation and release provider admission."""
    from cpu_queue import TaskCancelled

    async def send():
        if cancelled():
            raise TaskCancelled('Director task stopped by user')
        async with httpx.AsyncClient(timeout=timeout) as api:
            pending = asyncio.create_task(api.post(url, json=payload))
            try:
                while not pending.done():
                    await asyncio.wait({pending}, timeout=0.1)
                    if cancelled():
                        raise TaskCancelled('Director task stopped by user')
                return await pending
            finally:
                if not pending.done():
                    pending.cancel()
                    with suppress(asyncio.CancelledError):
                        await pending

    return asyncio.run(send())


def _request_safely(request: Mapping[str, Any]) -> str | Exception:
    """Preserve successful sibling results when one request in a batch fails."""
    try:
        return _request(request)
    except Exception as error:
        return error


def chat_completion(
    client,
    prompt: str,
    *,
    system_prompt: str = "Return only the requested result.",
    image_path: str | Path | None = None,
    max_tokens: int = 1024,
    response_format: Mapping[str, Any] | None = None,
    thinking_budget_tokens: int | None = None,
    label: str | None = None,
    service: str | None = None,
    seed: int | None = None,
    temperature: float | None = None,
    reference_image_paths: list | None = None,
) -> str:
    """Admit text and vision requests through their respective GPU providers.

    ``reference_image_paths`` are sent, small, after ``image_path``.
    """
    service = _resolve_service(image_path, service)
    if (os.environ.get("RENDER_WORKER_PROCESS") == "1"
            and os.environ.get("VIDEO_WORKER_PROCESS") != "1"):
        from gpu_tasks import submit
        from gpu_tasks import gpu_label
        arguments = {
            "prompt": prompt, "system_prompt": system_prompt,
            "image_path": str(image_path) if image_path else None,
            "max_tokens": max_tokens, "response_format": response_format,
            "thinking_budget_tokens": thinking_budget_tokens, "service": service,
        }
        if seed is not None:
            arguments['seed'] = seed
        if temperature is not None:
            arguments['temperature'] = temperature
        if reference_image_paths:
            arguments['reference_image_paths'] = [str(path) for path in reference_image_paths]
        return submit("gpu_llama", arguments, provider=service, label=label or gpu_label.get())

    from gpu_service import use_gpu_service

    request = {
        "prompt": prompt,
        "system_prompt": system_prompt,
        "image_path": image_path,
        "max_tokens": max_tokens,
        "response_format": response_format,
        "thinking_budget_tokens": thinking_budget_tokens, "service": service,
    }
    if seed is not None:
        request['seed'] = seed
    if temperature is not None:
        request['temperature'] = temperature
    if reference_image_paths:
        request['reference_image_paths'] = reference_image_paths
    with use_gpu_service(client, service):
        return _request(request)


def chat_completions(
    client,
    requests: list[Mapping[str, Any]],
    *,
    max_parallel: int = DEFAULT_MAX_PARALLEL_REQUESTS,
) -> list[str | Exception]:
    """Submit one bounded parallel request batch without switching GPU services."""
    if max_parallel < 1:
        raise ValueError("max_parallel must be positive")
    if not requests:
        return []

    if (os.environ.get("RENDER_WORKER_PROCESS") == "1"
            and os.environ.get("VIDEO_WORKER_PROCESS") != "1"):
        results = []
        for request in requests:
            try:
                results.append(chat_completion(client, **request))
            except Exception as error:
                results.append(error)
        return results

    from gpu_service import use_gpu_service

    groups = {}
    for position, request in enumerate(requests):
        service = _resolve_service(request.get("image_path"), request.get("service"))
        groups.setdefault(service, []).append((position, dict(request, service=service)))
    results = [None] * len(requests)
    for service, members in groups.items():
        with use_gpu_service(client, service):
            with ThreadPoolExecutor(max_workers=min(max_parallel, len(members))) as pool:
                for (position, request), result in zip(members, pool.map(_request_safely, [r for _, r in members])):
                    results[position] = result
    return results



def prompt_token_info(prompt, *, client=None, service="llama_context", label="Director · Measuring prompt context"):
    """Count the exact JSON-review chat prompt and report its service context size."""
    service = _resolve_service(service=service)
    if not isinstance(prompt, str):
        raise TypeError("Llama prompt must be a string")
    if (os.environ.get("RENDER_WORKER_PROCESS") == "1"
            and os.environ.get("VIDEO_WORKER_PROCESS") != "1"):
        from gpu_tasks import submit
        return submit("gpu_llama_tokens", {"prompt": prompt, "service": service},
                      provider=service, label=label)
    from gpu_service import use_gpu_service
    with use_gpu_service(client, service):
        with httpx.Client(timeout=httpx.Timeout(90, connect=15)) as api:
            base = _api_url(service)
            formatted = api.post(base + "/apply-template", json={
                "messages": [{"role": "system", "content":
                    "Return only the JSON object or JSON array requested by the user. Do not include explanations or markdown."},
                    {"role": "user", "content": prompt}],
                **_thinking_options(0)})
            formatted.raise_for_status()
            counted = api.post(base + "/tokenize", json={"content": formatted.json()["prompt"], "add_special": True})
            counted.raise_for_status()
            props = api.get(base + "/props")
            props.raise_for_status()
            return {"prompt_tokens": len(counted.json()["tokens"]),
                    "context_size": int(props.json()["default_generation_settings"]["n_ctx"])}
