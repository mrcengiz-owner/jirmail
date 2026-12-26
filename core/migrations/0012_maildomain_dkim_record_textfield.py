"""MailDomain.dkim_record alanını uzun domainler için TextField yap."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0011_mail_role_webmail_default'),
    ]

    operations = [
        migrations.AlterField(
            model_name='maildomain',
            name='dkim_record',
            field=models.TextField(blank=True, default=''),
        ),
    ]
