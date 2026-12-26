"""2FA (TOTP), Uygulama Parolaları, Mail Alias ve Kişi Rehberi modelleri."""
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0012_maildomain_dkim_record_textfield'),
    ]

    operations = [
        migrations.AddField(
            model_name='mailaccount',
            name='totp_enabled',
            field=models.BooleanField(default=False, help_text='2FA (TOTP) aktif mi'),
        ),
        migrations.AddField(
            model_name='mailaccount',
            name='totp_secret',
            field=models.CharField(blank=True, default='', help_text='Şifreli TOTP gizli anahtarı', max_length=255),
        ),
        migrations.AddField(
            model_name='mailaccount',
            name='totp_backup_codes',
            field=models.JSONField(blank=True, default=list, help_text='SHA-256 hashli kurtarma kodları'),
        ),
        migrations.CreateModel(
            name='MailAppPassword',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(max_length=100)),
                ('prefix', models.CharField(blank=True, default='', max_length=12)),
                ('password_hash', models.CharField(max_length=255)),
                ('is_active', models.BooleanField(db_index=True, default=True)),
                ('last_used_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('account', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='app_passwords',
                    to='core.mailaccount',
                )),
            ],
            options={'ordering': ['-created_at']},
        ),
        migrations.CreateModel(
            name='MailAlias',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('source_email', models.EmailField(max_length=254, unique=True)),
                ('destination_email', models.TextField(help_text='Hedef adres(ler), virgülle ayrılabilir')),
                ('is_active', models.BooleanField(db_index=True, default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('domain', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='aliases',
                    to='core.maildomain',
                )),
            ],
            options={'ordering': ['source_email']},
        ),
        migrations.CreateModel(
            name='MailContact',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('email', models.EmailField(max_length=254)),
                ('name', models.CharField(blank=True, default='', max_length=255)),
                ('frequency', models.PositiveIntegerField(default=1)),
                ('last_used_at', models.DateTimeField(auto_now=True)),
                ('account', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='contacts',
                    to='core.mailaccount',
                )),
            ],
            options={
                'ordering': ['-frequency', '-last_used_at'],
                'unique_together': {('account', 'email')},
            },
        ),
    ]
