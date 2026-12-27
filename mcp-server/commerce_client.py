from typing import Any
from urllib.parse import urlsplit

import httpx

from execution_transport import MCPExecutionRequestContext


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
        self._django_api_base_url = django_api_base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(
            base_url=self._django_api_base_url,
            timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 3)),
            follow_redirects=False,
        )
        self._owns_client = client is None

    def _validate_execution_origin(self) -> None:
        try:
            parsed = urlsplit(self._django_api_base_url)
            hostname = parsed.hostname
            _port = parsed.port
        except ValueError:
            raise CommerceAPIError(
                "insecure_execution_origin",
                "Django execution endpoint origin is invalid or insecure.",
            ) from None

        # The production Compose network is private, so permit only its exact
        # Django service endpoint in addition to loopback HTTP origins.
        loopback_http = hostname is not None and hostname.lower() in {
            "localhost",
            "127.0.0.1",
            "::1",
        }
        compose_django_http = (
            hostname is not None and hostname.lower() == "django" and _port == 8000
        )
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.netloc.endswith(":")
            or (
                parsed.scheme.lower() == "http"
                and not (loopback_http or compose_django_http)
            )
        ):
            raise CommerceAPIError(
                "insecure_execution_origin",
                "Django execution endpoint origin is invalid or insecure.",
            ) from None

    async def execute_authorized_operation(
        self,
        *,
        access_token: str,
        execution_context: MCPExecutionRequestContext,
    ) -> Any:
        """Call Django's exact execution route once with a request-scoped grant."""
        if (
            not isinstance(access_token, str)
            or not access_token.strip()
            or any(character.isspace() for character in access_token)
            or not isinstance(execution_context, MCPExecutionRequestContext)
        ):
            raise CommerceAPIError(
                "invalid_execution_context",
                "Authorized Django operation could not be completed.",
            ) from None
        self._validate_execution_origin()

        path = (
            f"/api/mcp/conversations/{execution_context.conversation_id}/"
            f"pending-actions/{execution_context.pending_action_id}/execute/"
        )
        body: dict[str, Any] = {"operation": execution_context.operation}
        if execution_context.target_order_id is not None:
            body["target_order_id"] = execution_context.target_order_id
        try:
            response = await self._client.request(
                "POST",
                path,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "X-Twiggy-Execution-Grant": execution_context.execution_grant,
                },
                json=body,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise CommerceAPIError(
                "backend_timeout",
                "Authorized Django operation timed out.",
            ) from None
        except httpx.RequestError:
            raise CommerceAPIError(
                "backend_unavailable",
                "Authorized Django operation could not be completed.",
            ) from None

        if 300 <= response.status_code < 400:
            raise CommerceAPIError(
                "backend_redirect_rejected",
                "Django execution endpoint redirects are not accepted.",
                status_code=response.status_code,
            )
        if not response.is_success:
            raise CommerceAPIError(
                "backend_execution_rejected",
                "Django rejected the authorized operation.",
                status_code=response.status_code,
            )
        try:
            return response.json()
        except ValueError:
            raise CommerceAPIError(
                "invalid_backend_response",
                "Django returned an invalid execution response.",
                status_code=response.status_code,
            ) from None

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
