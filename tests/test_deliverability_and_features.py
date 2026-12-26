"""Deliverability (anti-spam), 2FA TOTP, Encryption-at-Rest, ICS ve Auto-Responder testleri."""
from __future__ import annotations

import unittest

from jir_core.field_crypto import decrypt_if_needed, encrypt_if_needed, is_encrypted, scrub_snapshot_secrets
from jir_core.totp import (
    consume_backup_code,
    generate_backup_codes,
    generate_totp_secret,
    hash_backup_codes,
    totp_at,
    totp_uri,
    verify_totp,
)
from webmail.auto_responder import _should_skip_sender
from webmail.calendar_ics import build_ics_from_email, extract_event_datetime
from webmail.deliverability import html_to_plain_text, wrap_clean_html
from webmail.imap_client import _bodystructure_has_attachment


class TestDeliverabilityAndSecurityFeatures(unittest.TestCase):
    def test_html_to_plain_text_and_wrap_clean_html(self):
        plain = html_to_plain_text('<style>body{color:red}</style><p>Merhaba <b>Dünya</b></p><p>Test &amp; 1</p>')
        self.assertIn('Merhaba Dünya', plain)
        self.assertIn('Test & 1', plain)
        self.assertNotIn('color:red', plain)

        wrapped = wrap_clean_html('<p>Selam</p>')
        self.assertIn('<!DOCTYPE html>', wrapped)
        self.assertIn('<p>Selam</p>', wrapped)

    def test_totp_rfc6238_and_backup_codes(self):
        secret = generate_totp_secret()
        code = totp_at(secret, timestamp=1700000000)
        self.assertEqual(len(code), 6)
        self.assertTrue(verify_totp(secret, code, now=1700000005))
        self.assertFalse(verify_totp(secret, '000000', now=1700000005) and code != '000000')
        uri = totp_uri(secret, 'ali@sirketim.com')
        self.assertTrue(uri.startswith('otpauth://totp/'))
        self.assertIn(secret, uri)

        codes = generate_backup_codes(8)
        self.assertEqual(len(codes), 8)
        hashed = hash_backup_codes(codes)
        ok, remaining = consume_backup_code(hashed, codes[0])
        self.assertTrue(ok)
        self.assertEqual(len(remaining), 7)
        ok_again, _ = consume_backup_code(remaining, codes[0])
        self.assertFalse(ok_again)

    def test_field_crypto_roundtrip_and_plaintext_compat(self):
        self.assertEqual(decrypt_if_needed('legacy-plaintext-key'), 'legacy-plaintext-key')
        enc = encrypt_if_needed('sk-super-secret-key')
        self.assertTrue(is_encrypted(enc))
        self.assertNotIn('sk-super-secret-key', enc)
        self.assertEqual(decrypt_if_needed(enc), 'sk-super-secret-key')
        # Çift şifreleme yapmaz
        self.assertEqual(encrypt_if_needed(enc), enc)

    def test_scrub_snapshot_secrets(self):
        snap = {
            'domain': 'sirketim.com',
            'admin_password': 'secret123',
            'dns_credentials': {'api_token': 'cf_abc'},
            'db_manual': {'host': 'pg', 'password': 'dbpw'},
        }
        cleaned = scrub_snapshot_secrets(snap)
        self.assertEqual(cleaned['domain'], 'sirketim.com')
        self.assertEqual(cleaned['admin_password'], '***')
        self.assertEqual(cleaned['dns_credentials'], '***')
        self.assertEqual(cleaned['db_manual']['password'], '***')

    def test_calendar_ics_extraction(self):
        dt = extract_event_datetime('Toplantı 28.12.2026 saat 14:30 tarihinde yapılacak.')
        self.assertEqual((dt.year, dt.month, dt.day, dt.hour, dt.minute), (2026, 12, 28, 14, 30))
        ics = build_ics_from_email(
            subject='Proje Görüşmesi',
            body_text='28.12.2026 14:30 https://meet.google.com/abc-defg-hij',
            organizer_email='ali@sirketim.com',
        )
        self.assertIn('BEGIN:VCALENDAR', ics)
        self.assertIn('DTSTART:20261228T143000Z', ics)
        self.assertIn('https://meet.google.com/abc-defg-hij', ics)

    def test_auto_responder_loop_protection(self):
        self.assertTrue(_should_skip_sender('me@sirket.com', 'me@sirket.com'))
        self.assertTrue(_should_skip_sender('me@sirket.com', 'noreply@bank.com'))
        self.assertTrue(_should_skip_sender('me@sirket.com', 'MAILER-DAEMON@mx.example.com'))
        self.assertFalse(_should_skip_sender('me@sirket.com', 'musteri@firma.com'))

    def test_bodystructure_attachment_detection(self):
        self.assertFalse(_bodystructure_has_attachment((b'TEXT', b'PLAIN', (b'CHARSET', b'UTF-8'))))
        self.assertTrue(
            _bodystructure_has_attachment(
                [(b'TEXT', b'PLAIN'), (b'APPLICATION', b'PDF', None, None, None, b'BASE64', 1024, None, (b'ATTACHMENT', (b'FILENAME', b'fatura.pdf')))]
            )
        )

    def test_imap_folder_resolution_and_body_extraction(self):
        from webmail.imap_client import (
            _extract_raw_rfc822,
            _folder_tail_key,
            is_spam_folder_name,
            is_trash_folder_name,
        )

        self.assertEqual(_folder_tail_key('INBOX.Junk'), 'junk')
        self.assertEqual(_folder_tail_key('INBOX/Trash'), 'trash')
        self.assertTrue(is_spam_folder_name('INBOX.Junk'))
        self.assertTrue(is_spam_folder_name('Spam'))
        self.assertTrue(is_trash_folder_name('INBOX.Trash'))
        self.assertTrue(is_trash_folder_name('Trash'))
        self.assertEqual(_extract_raw_rfc822({b'BODY[]': b'From: a@b.com\r\n\r\nHi'}), b'From: a@b.com\r\n\r\nHi')
        self.assertEqual(_extract_raw_rfc822({b'RFC822': b'Hello'}), b'Hello')


if __name__ == '__main__':
    unittest.main()
