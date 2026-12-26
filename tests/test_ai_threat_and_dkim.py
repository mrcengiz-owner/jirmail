"""AI tehdit skoru, maliyet tahmini, Route53 TXT parçalama ve DKIM birim testleri."""
from __future__ import annotations

import unittest

from dns_providers.route53 import Route53Provider
from webmail.ai.audit import estimate_cost_usd
from webmail.ai.threat import compute_threat_score


class TestAiThreatAndDns(unittest.TestCase):
    def test_threat_score_clean_message(self):
        res = compute_threat_score(
            sender={'is_spoofed': False, 'is_probable_scam': False, 'auth': {'spf': 'pass', 'dkim': 'pass', 'dmarc': 'pass'}},
            ai_meta={'category': 'work'},
            subject='Haftalık toplantı notları',
            from_addr='ekip@sirketim.com',
        )
        self.assertEqual(res['score'], 0)
        self.assertEqual(res['level'], 'low')

    def test_threat_score_spoofed_phishing_high_critical(self):
        res = compute_threat_score(
            sender={
                'is_spoofed': True,
                'is_probable_scam': True,
                'from_email': 'bank@banka.com',
                'reply_to': 'attacker@evil.xyz',
                'auth': {'spf': 'fail', 'dkim': 'fail', 'dmarc': 'fail'},
            },
            ai_meta={'category': 'spam'},
            subject='Hesabınız askıya alındı - acil doğrulama',
            from_addr='bank@banka.com',
        )
        self.assertGreaterEqual(res['score'], 70)
        self.assertEqual(res['level'], 'critical')
        self.assertTrue(len(res['reasons']) >= 3)

    def test_estimate_cost_usd(self):
        cost = estimate_cost_usd('openai/gpt-4o-mini', prompt_tokens=1000, completion_tokens=500)
        self.assertGreater(cost, 0.0)
        self.assertLess(cost, 0.01)

    def test_route53_txt_chunking_for_long_dkim(self):
        long_dkim = 'v=DKIM1; k=rsa; p=' + ('A' * 380)
        formatted = Route53Provider._format_txt_value(long_dkim)
        parts = formatted.split('" "')
        self.assertEqual(len(parts), 2)
        self.assertTrue(formatted.startswith('"'))
        self.assertTrue(formatted.endswith('"'))


if __name__ == '__main__':
    unittest.main()
