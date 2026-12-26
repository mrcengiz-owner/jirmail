"""Güvenlik, doğrulama, yetki ve yol güvenliği birim testleri."""
from __future__ import annotations

import io
import os
import tarfile
import tempfile
import unittest

from core.mail_domains import domain_hosting_error, validate_username
from core.models import MailRole
from jir_core.dashboard_auth import WEAK_LOCAL_KEYS, safe_extract_tar
from jir_core.permissions import role_permissions
from monitoring.postfix_inspector import _QUEUE_LINE_RE
from webmail.asset_views import _resolve_asset


class TestSecurityAndValidation(unittest.TestCase):
    def test_validate_username_rejects_traversal_and_newlines(self):
        for bad in ('', '../etc', 'a/b', 'user\\name', 'user\nOK', '..admin', 'bad user', '-dash'):
            self.assertIsNotNone(validate_username(bad), f'Expected rejection for {bad!r}')
        for good in ('admin', 'ali.veli', 'support_01', 'info+tag', 'a-b'):
            self.assertIsNone(validate_username(good), f'Expected acceptance for {good!r}')

    def test_domain_hosting_error_blocks_reserved_and_invalid(self):
        self.assertIsNotNone(domain_hosting_error('gmail.com'))
        self.assertIsNotNone(domain_hosting_error('../evil.com'))
        self.assertIsNotNone(domain_hosting_error('not a domain'))
        self.assertIsNone(domain_hosting_error('sirketim.com'))

    def test_weak_local_keys_include_env_placeholders(self):
        for placeholder in (
            'GENERATE_A_RANDOM_KEY_HERE',
            'uzun_rastgele_anahtar',
            'jir-local-key-BURAYA-uzun-rastgele',
            'CHANGE_ME',
        ):
            self.assertIn(placeholder, WEAK_LOCAL_KEYS)

    def test_asset_views_blocks_path_traversal(self):
        self.assertIsNone(_resolve_asset('js/webmail/../../config/settings.py'))
        self.assertIsNone(_resolve_asset('js/webmail/../app.js'))
        self.assertIsNone(_resolve_asset('/etc/passwd'))

    def test_external_block_role_permissions(self):
        perms = role_permissions(MailRole.EXTERNAL_BLOCK)
        self.assertTrue(perms['can_send_mail'])
        self.assertTrue(perms['can_receive_mail'])
        self.assertTrue(perms['external_send_blocked'])
        self.assertFalse(perms['can_access_panel'])

    def test_safe_extract_tar_blocks_traversal_and_symlinks(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w:gz') as tar:
            info = tarfile.TarInfo(name='../../escape.txt')
            payload = b'pwned'
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        buf.seek(0)
        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(fileobj=buf, mode='r:gz') as tar:
                with self.assertRaises(ValueError):
                    safe_extract_tar(tar, tmp)

    def test_postfix_queue_regex_matches_active_and_held(self):
        active_line = '3F2A1B*    1234 Mon Dec 26 07:30:00  sender@example.com'
        held_line = '9C4D2E!    5678 Mon Dec 26 07:31:00  sender@example.com'
        deferred_line = '1A2B3C     9101 Mon Dec 26 07:32:00  sender@example.com'
        for line, expected_flag in ((active_line, '*'), (held_line, '!'), (deferred_line, '')):
            m = _QUEUE_LINE_RE.match(line)
            self.assertIsNotNone(m, f'Line did not match: {line}')
            self.assertEqual(m.group('flag'), expected_flag)


if __name__ == '__main__':
    unittest.main()
