import logging

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from core.logging import PhoneMaskFilter
from core.phone import mask_phone, mask_phones_in_text, normalize_tn_mobile


class NormalizeTunisianMobileTests(SimpleTestCase):
    def test_accepted_formats(self):
        for raw in ["22123456", "22 123 456", "+216 22 123 456", "0021622123456", "21622123456", "22-123-456", "٢٢١٢٣٤٥٦"]:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_tn_mobile(raw), "+21622123456")

    def test_all_mobile_prefixes(self):
        for prefix in "2459":
            self.assertEqual(normalize_tn_mobile(f"{prefix}1234567"), f"+216{prefix}1234567")

    def test_rejected(self):
        for raw in ["", None, "7123456", "712345678", "71234567", "+33612345678", "2212345a", "221234567"]:
            with self.subTest(raw=raw), self.assertRaises(ValidationError):
                normalize_tn_mobile(raw)


class MaskingTests(SimpleTestCase):
    def test_mask_phone(self):
        self.assertEqual(mask_phone("+21622123456"), "+216 •••• 34 56")

    def test_mask_in_text_keeps_dates(self):
        text = "sms to +21622123456 and 22 123 456 on 2026-12-11 at 10:30, id 42"
        masked = mask_phones_in_text(text)
        self.assertNotIn("22123456", masked)
        self.assertNotIn("22 123 456", masked)
        self.assertIn("2026-12-11", masked)
        self.assertIn("id 42", masked)

    def test_log_filter(self):
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "sent to %s", ("+21655123456",), None)
        PhoneMaskFilter().filter(record)
        self.assertNotIn("55123456", record.getMessage())
