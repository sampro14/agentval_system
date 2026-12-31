"""Tells a team's Slack channel that an evaluation regressed."""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("agenteval.alerts")


def allowed(url: str, hosts: list[str]) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.hostname in hosts and parts.port in (None, 443)
    except ValueError:
        return False


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a redirect could lead anywhere, past the host check


def post(url: str, text: str) -> None:
    body = json.dumps({"text": text}).encode()
    request = urllib.request.Request(url, data=body, headers={"content-type": "application/json"})
    with urllib.request.build_opener(_NoRedirects).open(request, timeout=10):
        pass


def _plain(text: str) -> str:
    """Agent output must not become Slack markup, such as a disguised link or @channel."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def regression_text(suite: str, comparison: dict[str, Any], results: list[dict[str, Any]], link: str) -> str:
    lines = [f":x: *{_plain(suite)}* regressed against its baseline"]
    for t in [t for t in comparison["tasks"] if t["status"] in ("regressed", "worse")][:10]:
        line = (
            f"• {_plain(t['task_id'])}: {t['baseline_passed']}/{t['baseline_runs']}"
            f" → {t['candidate_passed']}/{t['candidate_runs']}"
        )
        failure = next((r["failure"] for r in results if r["case"] == t["task_id"] and r.get("failure")), None)
        if failure:
            line += f" ({failure['category']}: {_plain(failure['cause'][:200])})"
        lines.append(line)
    return "\n".join([*lines, f"<{link}|Open the evaluation>"])


async def send(url: str, hosts: list[str], text: str) -> bool:
    """False if it could not be delivered. Never raises: an alert must not break an upload."""
    if not allowed(url, hosts):  # checked again here, in case the allowed hosts changed since it was saved
        return False
    try:
        await asyncio.to_thread(post, url, text)
        return True
    except (urllib.error.URLError, OSError) as exc:
        log.warning("alert not delivered: %s", type(exc).__name__)  # the URL is a secret, so don't log it
        return False
