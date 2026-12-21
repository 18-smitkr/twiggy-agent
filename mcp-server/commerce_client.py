from typing import Any

import httpx


class CommerceAPIError(Exception):
    def __init__(self, code: str, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message

    def as_dict(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.status_code is not None:
            error["status_code"] = self.status_code
        return error


class DjangoCommerceClient:
    """Async HTTP-only adapter for the authenticated Django commerce APIs."""

    def __init__(
        self,
        django_api_base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10,
    ) -> None:
        self._client = client or httpx.AsyncClient(
            base_url=django_api_base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 3)),
            follow_redirects=False,
        )
        self._owns_client = client is None

    async def request(
        self,
        method: str,
        path: str,
        *,
        access_token: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        try:
            response = await self._client.request(
                method,
                path,
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
                json=json_body,
            )
        except httpx.TimeoutException as exc:
            raise CommerceAPIError("backend_timeout", "Django API request timed out.") from exc
        except httpx.RequestError as exc:
            raise CommerceAPIError(
                "backend_unavailable",
                "Could not connect to the Django commerce API.",
            ) from exc

        if not response.is_success:
            message = _safe_error_message(response)
            raise CommerceAPIError(
                "backend_rejected_request" if response.status_code < 500 else "backend_error",
                message,
                status_code=response.status_code,
            )
        if response.status_code == 204 or not response.content:
            return {"status": "ok"}
        try:
            return response.json()
        except ValueError as exc:
            raise CommerceAPIError(
                "invalid_backend_response",
                "Django returned an invalid JSON response.",
                status_code=response.status_code,
            ) from exc

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _safe_error_message(response: httpx.Response) -> str:
    if response.status_code >= 500:
        return f"Django commerce API returned HTTP {response.status_code}."
    try:
        payload = response.json()
    except ValueError:
        return f"Django commerce API rejected the request (HTTP {response.status_code})."
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str) and detail:
            return detail[:300]
        if payload:
            return "; ".join(
                f"{key}: {', '.join(value) if isinstance(value, list) else str(value)}"
                for key, value in list(payload.items())[:5]
            )[:300]
    return f"Django commerce API rejected the request (HTTP {response.status_code})."
