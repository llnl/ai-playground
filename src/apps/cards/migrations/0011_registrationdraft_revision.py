from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cards", "0010_registrationdraft"),
    ]

    operations = [
        migrations.AddField(
            model_name="registrationdraft",
            name="revision",
            field=models.PositiveBigIntegerField(default=0),
        ),
    ]
