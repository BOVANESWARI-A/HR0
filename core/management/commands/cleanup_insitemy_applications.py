from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from core.models import JobApplication


class Command(BaseCommand):
    help = "Safely delete only specified InsiteMy JobApplication records."

    def add_arguments(self, parser):
        parser.add_argument("--ids", nargs="+", type=int, required=True)
        parser.add_argument("--confirm", action="store_true")

    def handle(self, *args, **options):
        ids = list(dict.fromkeys(options["ids"]))
        if set(ids) != {113, 117, 120}:
            raise CommandError("This safety command accepts exactly IDs 113, 117 and 120.")
        if not options["confirm"]:
            raise CommandError("Add --confirm after verifying the target records.")

        apps = list(JobApplication.objects.select_related("company", "candidate").filter(pk__in=ids).order_by("pk"))
        found = {app.pk for app in apps}
        missing = sorted(set(ids) - found)
        if missing:
            raise CommandError(f"Refusing to continue because these IDs do not exist: {missing}")

        wrong_company = [app.pk for app in apps if not app.company or app.company.name.strip().casefold() != "insitemy"]
        if wrong_company:
            raise CommandError(f"Refusing to delete non-InsiteMy applications: {wrong_company}")

        self.stdout.write("Verified targets:")
        for app in apps:
            self.stdout.write(f"  #{app.pk} | {app.company.name} | {app.candidate.email}")

        with transaction.atomic():
            JobApplication.objects.filter(pk__in=ids).delete()

        self.stdout.write(self.style.SUCCESS("Deleted exactly the three verified InsiteMy application records."))
