"""Secret-free liveness and database/migration readiness endpoints."""

import logging

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.http import JsonResponse
from django.views.decorators.http import require_GET

logger = logging.getLogger("twiggy.health")


@require_GET
def liveness(_request):
    return JsonResponse({"status": "ok"})


@require_GET
def readiness(_request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception as exc:
        logger.warning(
            "readiness failed category=database error_type=%s",
            type(exc).__name__,
        )
        return JsonResponse({"status": "not_ready"}, status=503)

    try:
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    except Exception as exc:
        logger.warning(
            "readiness failed category=migrations error_type=%s",
            type(exc).__name__,
        )
        return JsonResponse({"status": "not_ready"}, status=503)
    if pending:
        logger.warning("readiness failed category=pending_migrations count=%d", len(pending))
        return JsonResponse({"status": "not_ready"}, status=503)
    return JsonResponse({"status": "ready"})
