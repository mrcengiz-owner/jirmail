"""AI bildirim tercihleri, audit log ve API maliyet/token takibi."""
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0012_maildomain_dkim_record_textfield'),
        ('webmail', '0007_ai_approval_vip'),
    ]

    operations = [
        migrations.AddField(
            model_name='mailagentprofile',
            name='notify_sound',
            field=models.BooleanField(default=False, help_text='Uygulama içi sesli bildirim'),
        ),
        migrations.AddField(
            model_name='mailagentprofile',
            name='notify_browser',
            field=models.BooleanField(default=False, help_text='Tarayıcı Notification API bildirimi'),
        ),
        migrations.AddField(
            model_name='mailagentprofile',
            name='notify_urgent_only',
            field=models.BooleanField(default=True, help_text='Yalnızca acil veya onay bekleyen olaylarda bildir'),
        ),
        migrations.CreateModel(
            name='MailAiAuditLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action_type', models.CharField(db_index=True, max_length=32)),
                ('source', models.CharField(default='ai', max_length=24)),
                ('uid', models.PositiveIntegerField(default=0)),
                ('folder', models.CharField(blank=True, default='INBOX', max_length=255)),
                ('target', models.CharField(blank=True, default='', max_length=255)),
                ('subject', models.CharField(blank=True, default='', max_length=998)),
                ('from_addr', models.CharField(blank=True, default='', max_length=500)),
                ('status', models.CharField(db_index=True, default='ok', max_length=16)),
                ('detail', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('account', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='ai_audit_logs',
                    to='core.mailaccount',
                )),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
        migrations.CreateModel(
            name='MailAiUsageLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('provider', models.CharField(default='openrouter', max_length=32)),
                ('model', models.CharField(blank=True, default='', max_length=128)),
                ('operation', models.CharField(db_index=True, default='chat', max_length=32)),
                ('prompt_tokens', models.PositiveIntegerField(default=0)),
                ('completion_tokens', models.PositiveIntegerField(default=0)),
                ('total_tokens', models.PositiveIntegerField(default=0)),
                ('estimated_cost_usd', models.FloatField(default=0.0)),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('account', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='ai_usage_logs',
                    to='core.mailaccount',
                )),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
    ]
