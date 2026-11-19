from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0023_audittrail_forward_confirmation"),
    ]

    operations = [
        migrations.AlterField(
            model_name="userprofile",
            name="application_type",
            field=models.CharField(
                choices=[
                    ("macro_kiosk", "Macro Kiosk"),
                    ("insitemy", "InsiteMy"),
                    ("tecforte", "Tecforte Sdn Bhd"),
                    ("raddish", "Raddish Technology"),
                    ("nevigate", "Nevigate Global Network"),
                ],
                default="macro_kiosk",
                max_length=30,
            ),
        ),
    ]
