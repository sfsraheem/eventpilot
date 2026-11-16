"""Thin async HTTP client for the Event API.

The MCP server only ever talks to the database through this client — the API is
the single place where business rules are enforced.
"""

import os
from typing import Any

import httpx


class EventApiError(Exception):
    """Non-2xx response from the Event API, keeping its machine-readable error code."""

    def __init__(self, status: int, error: str, detail: str) -> None:
        super().__init__(f"{status} {error}: {detail}")
        self.status = status
        self.error = error
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.error, "detail": self.detail, "status": self.status}


class EventApiClient:
    def __init__(self, base_url: str | None = None, http: httpx.AsyncClient | None = None) -> None:
        # `http` is injectable so tests can route requests straight into the ASGI app.
        self._http = http or httpx.AsyncClient(
            base_url=base_url or os.getenv("EVENT_API_URL", "http://localhost:8000"),
            timeout=10.0,
        )

    async def _request(self, method: str, path: str, json: dict | None = None) -> Any:
        try:
            r = await self._http.request(method, path, json=json)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # The request never reached the API: nothing was written. Safe to retry as is.
            raise EventApiError(503, "api_unreachable", f"Event API unreachable (not sent): {exc!r}")
        except httpx.TransportError as exc:
            # Sent, but no (complete) response: read timeout, dropped connection... The API
            # may have committed the write. A retry must check before creating again.
            raise EventApiError(503, "api_response_lost", f"no response from the Event API (may have been applied): {exc!r}")
        if r.status_code >= 400:
            try:
                body = r.json()
                raise EventApiError(r.status_code, body["error"], body["detail"])
            except (ValueError, KeyError, TypeError):
                raise EventApiError(r.status_code, "http_error", r.text[:500])
        return None if r.status_code == 204 else r.json()

    # ---- events ----
    async def create_event(self, body: dict) -> dict:
        return await self._request("POST", "/events", body)

    async def get_event(self, event_id: str) -> dict:
        return await self._request("GET", f"/events/{event_id}")

    async def list_events(self) -> list[dict]:
        return await self._request("GET", "/events")

    async def delete_event(self, event_id: str) -> None:
        await self._request("DELETE", f"/events/{event_id}")

    # ---- documents ----
    async def search_documents(self, body: dict) -> list[dict]:
        return await self._request("POST", "/documents/search", body)

    # ---- speakers ----
    async def add_speaker(self, event_id: str, body: dict) -> dict:
        return await self._request("POST", f"/events/{event_id}/speakers", body)

    async def list_speakers(self, event_id: str) -> list[dict]:
        return await self._request("GET", f"/events/{event_id}/speakers")

    async def delete_speaker(self, speaker_id: str) -> None:
        await self._request("DELETE", f"/speakers/{speaker_id}")

    # ---- sessions ----
    async def add_session(self, event_id: str, body: dict) -> dict:
        return await self._request("POST", f"/events/{event_id}/sessions", body)

    async def list_sessions(self, event_id: str) -> list[dict]:
        return await self._request("GET", f"/events/{event_id}/sessions")

    async def delete_session(self, session_id: str) -> None:
        await self._request("DELETE", f"/sessions/{session_id}")

    # ---- booths ----
    async def create_booth(self, event_id: str, body: dict) -> dict:
        return await self._request("POST", f"/events/{event_id}/booths", body)

    async def list_booths(self, event_id: str) -> list[dict]:
        return await self._request("GET", f"/events/{event_id}/booths")

    async def delete_booth(self, booth_id: str) -> None:
        await self._request("DELETE", f"/booths/{booth_id}")
