"""Unit tests for the tinyhost public temp-mail EmailSource.

Regression focus: tinyhost forwards the sender's raw Date header but DROPS its
offset. Meta stamps muse.ai signup mail in PST, so a code that arrived at
19:15:23 UTC is stored as "2026-12-12T11:15:23". Interpreting that naive value
as UTC made it look 8h stale, the `since` cutoff dropped it, and the poll timed
out while the code sat in the mailbox (muse run 2026-12-12 19:15Z).
"""

from __future__ import annotations

import unittest
from unittest import mock

from register_core.contracts import Mailbox
from register_core.email.sources import tinyhost as tinyhost_mod
from register_core.email.sources.tinyhost import TinyhostSource, _parse_mail_ts
from register_core.errors import MailMissError

NOW = 1797100000.0  # arbitrary fixed epoch


class _Clock:
    """Deterministic clock so the poll loop's deadline is reached instantly."""

    def __init__(self, start: float) -> None:
        self.t = start

    def time(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += max(0.0, float(seconds))

    mktime = staticmethod(tinyhost_mod.time.mktime)
    strptime = staticmethod(tinyhost_mod.time.strptime)


def _mail(date: str, code: str = "748382") -> dict:
    return {
        "id": 1,
        "subject": "Confirm your email for your new Meta account",
        "sender": "Meta <security@account.meta.com>",
        "date": date,
        "body": "",
        "html_body": f"Please confirm your email ... Confirmation code {code}",
    }


def _mailbox() -> Mailbox:
    return Mailbox(
        address="abc123defg@novasub.click",
        token="",
        provider="tinyhost",
        meta={"domain": "novasub.click", "local": "abc123defg"},
    )


class TestParseMailTs(unittest.TestCase):
    def test_naive_timestamp_is_not_tz_known(self) -> None:
        ts, known = _parse_mail_ts("2026-12-12T11:15:23")
        self.assertFalse(known)
        self.assertGreater(ts, 0)

    def test_utc_suffix_is_tz_known(self) -> None:
        ts, known = _parse_mail_ts("2026-12-12T11:15:23Z")
        self.assertTrue(known)
        self.assertGreater(ts, 0)

    def test_explicit_offset_is_tz_known(self) -> None:
        _, known = _parse_mail_ts("2026-12-12T11:15:23+08:00")
        self.assertTrue(known)

    def test_epoch_seconds_are_tz_known(self) -> None:
        self.assertEqual(_parse_mail_ts(1797100000), (1797100000.0, True))

    def test_empty_and_none(self) -> None:
        self.assertEqual(_parse_mail_ts(None), (0.0, False))
        self.assertEqual(_parse_mail_ts("   "), (0.0, False))
        self.assertEqual(_parse_mail_ts("not-a-date"), (0.0, False))


class TestPollOtpFreshness(unittest.TestCase):
    def _source(self, mails: list[dict]) -> TinyhostSource:
        src = TinyhostSource()
        src._get_json = lambda url, timeout=20: {"emails": mails}  # type: ignore[method-assign]
        return src

    def _poll(self, src: TinyhostSource, **kw):
        clock = _Clock(NOW)
        with mock.patch.object(tinyhost_mod, "time", clock):
            return src.poll_otp(_mailbox(), timeout_s=180, poll_interval_s=3, **kw)

    def test_naive_pst_style_date_still_matches(self) -> None:
        # Mail stored 8h "behind" now — exactly the Meta/PST shape that timed out.
        stale_looking = "2026-12-12T11:15:23"
        src = self._source([_mail(stale_looking)])
        otp = self._poll(src, sender_hint="account.meta.com")
        self.assertEqual(otp.code, "748382")

    def test_explicit_offset_old_mail_is_dropped(self) -> None:
        import datetime as _dt

        old = _dt.datetime.fromtimestamp(NOW - 3600, tz=_dt.timezone.utc)
        src = self._source([_mail(old.strftime("%Y-%m-%dT%H:%M:%SZ"))])
        with self.assertRaises(MailMissError):
            self._poll(src, sender_hint="account.meta.com", newer_than_epoch=NOW)

    def test_explicit_offset_fresh_mail_matches(self) -> None:
        import datetime as _dt

        fresh = _dt.datetime.fromtimestamp(NOW - 5, tz=_dt.timezone.utc)
        src = self._source([_mail(fresh.strftime("%Y-%m-%dT%H:%M:%SZ"))])
        otp = self._poll(src, sender_hint="account.meta.com", newer_than_epoch=NOW)
        self.assertEqual(otp.code, "748382")

    def test_foreign_sender_is_ignored(self) -> None:
        src = self._source(
            [
                {
                    "id": 2,
                    "subject": "newsletter",
                    "sender": "Team <hi@example.com>",
                    "date": "2026-12-12T11:15:23",
                    "html_body": "code 111111",
                }
            ]
        )
        with self.assertRaises(MailMissError):
            self._poll(src, sender_hint="account.meta.com")


if __name__ == "__main__":
    unittest.main()
