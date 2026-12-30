import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kyverno"))
import resolve


class KyvernoResolveFetchTests(unittest.TestCase):
    url = "https://raw.githubusercontent.com/kyverno/website/main/src/content/docs/docs/installation/releases.md"

    def error(self, status):
        return HTTPError(self.url, status, "fixture", None, io.BytesIO())

    @patch("resolve.time.sleep")
    @patch("resolve.urllib.request.urlopen")
    def test_503_recovers_from_same_authoritative_url(self, fetch, sleep):
        fetch.side_effect = [self.error(503), self.error(503), io.BytesIO(b"vendor metadata")]
        self.assertEqual(resolve.fetch(self.url), b"vendor metadata")
        self.assertEqual([call.args[0].full_url for call in fetch.call_args_list], [self.url] * 3)
        self.assertEqual([call.kwargs["timeout"] for call in fetch.call_args_list], [30] * 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 10])

    @patch("resolve.time.sleep")
    @patch("resolve.urllib.request.urlopen")
    def test_persistent_503_is_bounded_and_fails_closed(self, fetch, sleep):
        fetch.side_effect = [self.error(503) for _ in range(4)]
        with self.assertRaises(HTTPError) as failure:
            resolve.fetch(self.url)
        self.assertEqual(failure.exception.code, 503)
        self.assertEqual(fetch.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 10, 20])

    @patch("resolve.time.sleep")
    @patch("resolve.urllib.request.urlopen")
    def test_permanent_http_error_is_not_retried(self, fetch, sleep):
        for status in (401, 403, 404):
            with self.subTest(status=status):
                fetch.reset_mock()
                fetch.side_effect = self.error(status)
                with self.assertRaises(HTTPError):
                    resolve.fetch(self.url)
                fetch.assert_called_once()
                sleep.assert_not_called()

    @patch("resolve.time.sleep")
    @patch("resolve.urllib.request.urlopen")
    def test_retry_does_not_bypass_support_matrix_validation(self, fetch, sleep):
        fetch.side_effect = [self.error(503), io.BytesIO(b"not a vendor support matrix")]
        with self.assertRaisesRegex(AssertionError, "Vendor support matrix unavailable"):
            resolve.supported_kubernetes("1.18.0")
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once_with(5)

    @patch("resolve.time.sleep")
    @patch("resolve.urllib.request.urlopen")
    def test_success_never_sleeps(self, fetch, sleep):
        fetch.return_value = io.BytesIO(b"verified input")
        self.assertEqual(resolve.fetch(self.url), b"verified input")
        fetch.assert_called_once()
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
