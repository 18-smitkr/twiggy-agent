import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from orders.services import advance_due_orders


class Command(BaseCommand):
    help = "Advance due orders through their configured status lifecycle."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--once",
            action="store_true",
            help="Process currently due transitions once and exit.",
        )
        parser.add_argument(
            "--interval",
            type=float,
            default=settings.ORDER_SIMULATOR_INTERVAL_SECONDS,
            help="Seconds between processing passes in continuous mode.",
        )

    def handle(self, *args, once: bool, interval: float, **options) -> None:
        if interval <= 0:
            raise CommandError("--interval must be greater than zero.")
        while True:
            try:
                changed = advance_due_orders()
            finally:
                connections.close_all()
            self.stdout.write(f"Advanced {changed} order(s).")
            if once:
                return
            time.sleep(interval)
