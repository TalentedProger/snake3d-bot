"""Transport behavior for the read-only test API client."""

import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import probe


class Response(io.BytesIO):
    status = 200


class ProbeTests(unittest.TestCase):
    def test_retries_tls_transport_failure_then_reads_response(self):
        response = Response(b'{"rounds":[],"now":"test"}')
        with patch.object(probe, "urlopen", side_effect=[URLError("TLS handshake timed out"), response]) as open_mock, \
             patch.object(probe.time, "sleep") as sleep_mock:
            status, body = probe.get_json("rounds", "test-token", timeout=1, attempts=4)
        self.assertEqual(200, status)
        self.assertEqual([], body["rounds"])
        self.assertEqual(2, open_mock.call_count)
        sleep_mock.assert_called_once_with(0.5)

    def test_http_error_is_returned_without_retry(self):
        error = HTTPError("https://example.test/api/rounds", 403, "Forbidden",
                          {"Content-Type": "application/json"},
                          io.BytesIO(b'{"error":"invalid token","errCode":15}'))
        with patch.object(probe, "urlopen", side_effect=error) as open_mock:
            status, body = probe.get_json("rounds", "test-token", attempts=4)
        self.assertEqual(403, status)
        self.assertEqual(15, body["errCode"])
        open_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
