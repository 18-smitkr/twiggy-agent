"""Accept forwarded HTTPS metadata only from configured proxy addresses."""

from __future__ import annotations

from ipaddress import ip_address

from django.conf import settings


class TrustedProxyForwardedProtoMiddleware:
    """Strip spoofable forwarded-proto headers from non-proxy clients."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.trusted_networks = settings.TRUSTED_PROXY_NETWORKS

    def __call__(self, request):
        raw_address = request.META.get("REMOTE_ADDR", "")
        try:
            address = ip_address(raw_address)
        except ValueError:
            address = None
        trusted = address is not None and any(
            address in network for network in self.trusted_networks
        )
        forwarded_proto = request.META.get("HTTP_X_FORWARDED_PROTO", "").strip().casefold()
        if not trusted or forwarded_proto not in {"http", "https"}:
            request.META.pop("HTTP_X_FORWARDED_PROTO", None)
        else:
            request.META["HTTP_X_FORWARDED_PROTO"] = forwarded_proto
        return self.get_response(request)
