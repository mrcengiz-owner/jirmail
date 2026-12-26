"""MailAgentProfile için aylık AI bütçe limiti."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('webmail', '0008_ai_audit_usage_notifications'),
    ]

    operations = [
        migrations.AddField(
            model_name='mailagentprofile',
            name='monthly_budget_usd',
            field=models.FloatField(default=0.0, help_text='Aylık AI bütçe limiti (USD; 0 = sınırsız)'),
        ),
    ]
