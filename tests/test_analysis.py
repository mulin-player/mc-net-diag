"""Small deterministic checks for the diagnosis rules."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from netdiag import analysis
from netdiag.state import decode_code, encode_code

BASE = 1_700_000_000_000


def make_report(role, gateway_loss=(), public_loss=(), relay_loss=(),
                lag=False, upload_mbps=1.5, upload_limit=0,
                duration=40, start_offset=0):
    samples = {}
    for key, base_rtt in (("gateway", 2.0), ("public", 45.0), ("relay", 30.0)):
        losses = {"gateway": gateway_loss, "public": public_loss, "relay": relay_loss}[key]
        rows = []
        for i in range(duration):
            ok = i not in set(losses)
            rows.append(
                {
                    "t": BASE + start_offset + i * 1000,
                    "ok": ok,
                    "rtt": base_rtt if ok else None,
                }
            )
        samples[key] = rows
    events = []
    if lag:
        events.append(
            {
                "t": BASE + start_offset + 10000,
                "type": "server_lag",
                "label": "服务端卡顿",
                "detail": "Can't keep up! Did the system time change",
            }
        )
    return {
        "version": 1,
        "session_id": "T1",
        "role": role,
        "created_at_ms": BASE + start_offset + duration * 1000,
        "started_at_ms": BASE + start_offset,
        "ended_at_ms": BASE + start_offset + duration * 1000,
        "clock_offset_ms": 0.0,
        "clock_synced": True,
        "time_source": "test",
        "targets": [
            {"key": "gateway", "label": "网关", "host": "192.168.1.1"},
            {"key": "public", "label": "公网参照", "host": "223.5.5.5"},
            {"key": "relay", "label": "中转节点", "host": "198.51.100.24"},
        ],
        "config": {
            "node_host": "198.51.100.24",
            "remote_port": 12345,
            "local_port": 25565,
            "public_ref": "223.5.5.5",
            "duration_sec": duration,
            "upload_limit_mbps": upload_limit,
        },
        "samples": samples,
        "tcp": {},
        "upload": [
            {"t": BASE + start_offset + i * 1000, "mbps": upload_mbps}
            for i in range(duration)
        ],
        "events": events,
        "server": {
            "log_available": role == "host",
            "log_source": "server" if role == "host" else None,
            "lag_events": 1 if (lag and role == "host") else 0,
        },
    }


class DiagnosisTests(unittest.TestCase):
    def assert_cause(self, cause, host, friend):
        result = analysis.diagnose(host, friend)
        self.assertEqual(result["cause"], cause, result.get("reasons"))
        self.assertEqual(result["status"], "ok")
        return result

    def test_friend_link(self):
        host = make_report("host")
        friend = make_report("friend", relay_loss=(10, 11))
        self.assert_cause("friend_link", host, friend)

    def test_friend_local(self):
        host = make_report("host")
        friend = make_report("friend", gateway_loss=(10, 11), relay_loss=(10, 11))
        self.assert_cause("friend_local", host, friend)

    def test_host_local(self):
        host = make_report("host", gateway_loss=(10, 11), relay_loss=(10, 11))
        friend = make_report("friend")
        self.assert_cause("host_local", host, friend)

    def test_host_link(self):
        host = make_report("host", relay_loss=(10, 11))
        friend = make_report("friend")
        self.assert_cause("host_link", host, friend)

    def test_relay_node(self):
        host = make_report("host", relay_loss=(10, 11))
        friend = make_report("friend", relay_loss=(10, 11))
        self.assert_cause("relay_node", host, friend)

    def test_host_server(self):
        host = make_report("host", lag=True)
        friend = make_report("friend")
        self.assert_cause("host_server", host, friend)

    def test_host_upload(self):
        host = make_report("host", upload_mbps=12.0, upload_limit=10)
        friend = make_report("friend")
        self.assert_cause("host_upload", host, friend)

    def test_no_evidence(self):
        host = make_report("host")
        friend = make_report("friend")
        self.assert_cause("no_evidence", host, friend)

    def test_waiting(self):
        host = make_report("host")
        self.assertEqual(analysis.diagnose(host, None)["status"], "waiting")
        friend = make_report("friend")
        self.assertEqual(analysis.diagnose(None, friend)["status"], "waiting")

    def test_no_overlap(self):
        host = make_report("host")
        friend = make_report("friend", start_offset=38000)
        result = analysis.diagnose(host, friend)
        self.assertEqual(result["status"], "insufficient")

    def test_suggestions_for_each_cause(self):
        host = make_report("host")
        friend = make_report("friend", relay_loss=(10, 11))
        result = analysis.diagnose(host, friend)
        suggestions = analysis.build_suggestions(result)
        self.assertEqual(len(suggestions["sections"]), 2)
        self.assertTrue(suggestions["share_text"])
        self.assertTrue(suggestions["do_not"])

    def test_code_roundtrip(self):
        config = {
            "node_host": "198.51.100.24",
            "remote_port": 12345,
            "local_port": 25565,
            "public_ref": "223.5.5.5",
            "duration_sec": 300,
        }
        code = encode_code("ABCD", config)
        decoded = decode_code(code)
        self.assertEqual(decoded["sid"], "ABCD")
        self.assertEqual(decoded["node_host"], config["node_host"])
        self.assertEqual(decoded["remote_port"], 12345)
        with self.assertRaises(ValueError):
            decode_code("not-a-code")


if __name__ == "__main__":
    unittest.main()
