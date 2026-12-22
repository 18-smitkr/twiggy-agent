from django.core.management.base import BaseCommand, CommandError
from genie.client import GeminiClientError, GeminiConfigurationError, generate_text

class Command(BaseCommand):
    help = "Check Gemini connectivity with a short Interactions API request."
    def handle(self, *args, **options):
        try:
            output = generate_text("Reply with exactly: TWIGGY GEMINI CONNECTED")
        except (GeminiConfigurationError, GeminiClientError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(output)
