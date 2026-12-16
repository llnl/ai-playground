from django.conf import settings
from django.core.validators import FileExtensionValidator
from django.db import migrations, models
import django.db.models.deletion
import apps.cards.models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("cards", "0009_card_descriptions_and_logo"),
    ]

    operations = [
        migrations.CreateModel(
            name="RegistrationDraft",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("resource_type", models.CharField(blank=True, choices=[("mcp_server", "MCP Server"), ("agent", "Agent"), ("skill", "Skill")], max_length=20)),
                ("basic_data", models.JSONField(blank=True, default=dict)),
                ("profile_data", models.JSONField(blank=True, default=dict)),
                ("ownership_data", models.JSONField(blank=True, default=list)),
                ("version_data", models.JSONField(blank=True, default=dict)),
                ("discovery_data", models.JSONField(blank=True, default=dict)),
                ("related_data", models.JSONField(blank=True, default=dict)),
                ("completed_steps", models.JSONField(blank=True, default=list)),
                ("logo", models.ImageField(blank=True, upload_to="cards/drafts/logos/", validators=[FileExtensionValidator(allowed_extensions=["png", "jpg", "jpeg", "webp"]), apps.cards.models.validate_logo_size])),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("expires_at", models.DateTimeField()),
                ("owner", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="card_registration_draft", to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
