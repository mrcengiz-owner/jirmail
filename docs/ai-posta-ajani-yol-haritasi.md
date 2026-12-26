# Jîr-Mail AI Posta Ajanı — Yol Haritası

> **Amaç:** E-postanın tamamını yapay zekanın yönetmesi — sınıflandırma, organize, yanıt, onay, VIP, tehdit skoru, denetim ve maliyet takibi.

**Güncelleme:** Telegram / WhatsApp bildirimleri **kapsam dışı** (şimdilik). Uygulama içi SSE + toast + ses + tarayıcı Notification API aktif.

---

## Tamamlanan Fazlar

| Faz | İçerik | Durum |
|-----|--------|-------|
| **0** | Temel ajan: triage, organize, kurallar, digest, Celery, AI panel | ✅ |
| **1** | Akıllı yanıt: draft, send, yanıt bekleyenler | ✅ |
| **2** | Uygulama içi bildirim: SSE `approval_update`, toast, sesli uyarı, tarayıcı `Notification` API ve bildirim tercihleri | ✅ |
| **3** | Onay kuyruğu: `MailAiPendingAction`, onayla/reddet, assist & otopilot modu, prompt-injection güvenliği | ✅ |
| **4** | VIP gönderenler (`MailVipSender`), birleşik dolandırıcılık/tehdit skoru (`0–100`), bounce çözüm önerisi + AI açıklaması, 24s triage widget | ✅ |
| **5** | Kural önerileri (`GET /ai/rule-suggestions`), zamanlanmış brifing (günlük/haftalık + UTC saat UI), AI Audit Log (`MailAiAuditLog`), API token/maliyet takibi (`MailAiUsageLog`) | ✅ |
| **UI v5** | Modern webmail: ajan komut çubuğu, onay sekmesi, masaüstü AI docking, kart tasarım | ✅ |

---

## Deploy

```bash
docker exec jir_django python manage.py migrate
docker compose restart django celery celery-beat
```

Webmail cache: `?v=20261226a`
