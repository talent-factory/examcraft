"""Thin Moodle REST helper for the feedback push (TF-435).

Reuses the conventions from services/import_drivers/moodle_api_driver.py:
POST to <base>/webservice/rest/server.php with wstoken in the body, and
treat the HTTP-200 ``{"exception": ...}`` envelope as an error.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from services.moodle_http import MoodleUrlNotAllowed, moodle_endpoint, post_moodle

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 30.0


class MoodleWsError(Exception):
    """A Moodle Web Service call failed (transport or Moodle exception)."""


def flatten_moodle_params(value: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested dict/list params into Moodle's bracket notation.

    {"a": [{"b": 1}]} -> {"a[0][b]": 1}. Scalars pass through unchanged.

    Callers always pass a dict at the top level; a bare scalar would land in
    ``out[""]`` (empty key), but that branch is only reached via recursion with
    a non-empty prefix, so the empty-key case never occurs in practice.
    """
    out: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, val in value.items():
            child = f"{prefix}[{key}]" if prefix else str(key)
            out.update(flatten_moodle_params(val, child))
    elif isinstance(value, (list, tuple)):
        for idx, val in enumerate(value):
            out.update(flatten_moodle_params(val, f"{prefix}[{idx}]"))
    else:
        out[prefix] = value
    return out


def call_moodle(
    base_url: str,
    token: str,
    function: str,
    params: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    """POST one WS call and unwrap Moodle's canonical error envelope."""
    try:
        endpoint = moodle_endpoint(base_url)
    except MoodleUrlNotAllowed as exc:
        logger.warning("Moodle-Adresse nicht erlaubt (%s): %s", function, exc)
        raise MoodleWsError(
            "Die Moodle-Adresse ist nicht erlaubt. Bitte die Moodle-Verbindung anpassen."
        ) from exc
    data = {
        "wstoken": token,
        "moodlewsrestformat": "json",
        "wsfunction": function,
        **flatten_moodle_params(params),
    }
    try:
        response = post_moodle(endpoint, data, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
    # The message ends up in the job result that users can read: the cause goes
    # to the log only.
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        logger.warning("Moodle-WS HTTP %s (%s)", status, function)
        raise MoodleWsError(
            f"Moodle-WS antwortete mit HTTP {status} ({function})"
        ) from exc
    except httpx.HTTPError as exc:
        logger.warning("Moodle-WS nicht erreichbar (%s): %s", function, exc)
        raise MoodleWsError(f"Moodle-WS nicht erreichbar ({function})") from exc
    except ValueError as exc:
        # A 200 with a non-JSON body (proxy/WAF/captive-portal HTML page).
        # json.JSONDecodeError is a ValueError; funnel it through the same
        # canonical wrapper so every call site sees a MoodleWsError, not a
        # raw decode error.
        raise MoodleWsError(f"Moodle-WS lieferte kein JSON ({function})") from exc

    if isinstance(payload, dict) and payload.get("exception"):
        logger.warning(
            "Moodle-WS Fehler (%s): errorcode=%s message=%s",
            function,
            payload.get("errorcode"),
            payload.get("message"),
        )
        raise MoodleWsError(f"Moodle hat die Anfrage abgelehnt ({function})")
    return payload
