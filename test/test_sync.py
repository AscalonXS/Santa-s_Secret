import sys
import types
import unittest
from unittest.mock import patch

import sync_service

class SyncServiceTests(unittest.TestCase):
    def test_only_db_authorized_channels_are_queried(self):
        sent = []
        db = types.SimpleNamespace(
            user_channels=lambda user_id, room_id: [
                {"channel": "GROUP", "channel_key": "GROUP"}
            ],
            get_messages_after=lambda room_id, channel_key, after_seq, limit: [
                {"seq": 1, "sender_id": 8, "body": "hello", "ts": "t"}
            ] if after_seq == 0 else [],
        )
        registry = types.SimpleNamespace(send_to_conn=lambda conn_id, obj: sent.append(obj) or True)
        with patch.object(sync_service, "_load_module", side_effect=lambda *names: db if names[0] == "db" else registry):
            sync_service.handle_sync(8, "c1", {"room_id": 2, "req_id": "r1", "cursors": {"GROUP": 0, "TO_SANTA": 999}})
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["action"], "SYNC_BATCH")
        self.assertEqual(sent[0]["messages"][0]["seq"], 1)
        self.assertTrue(sent[0]["messages"][0]["mine"])

    def test_invalid_room_id_returns_bad_field(self):
        sent = []
        registry = types.SimpleNamespace(send_to_conn=lambda conn_id, obj: sent.append(obj) or True)
        with patch.object(sync_service, "_load_module", return_value=registry):
            sync_service.handle_sync(1, "c1", {"room_id": -1, "req_id": "r", "cursors": {}})
        self.assertEqual(sent[0]["code"], "BAD_FIELD")

if __name__ == "__main__":
    unittest.main()
