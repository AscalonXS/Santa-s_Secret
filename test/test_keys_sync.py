
import base64
import json
import os
import unittest
from unittest.mock import patch

import db
import handlers
import sync_service
from test_rooms import HandlerTestCase


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def make_pubkey() -> str:
    return b64(b"\x04" + os.urandom(64))


def make_wrapped(**override) -> dict:
    wrapped = {"salt": b64(os.urandom(16)), "iters": 210_000,
               "iv": b64(os.urandom(12)), "ciphertext": b64(os.urandom(154))}
    wrapped.update(override)
    return wrapped


class KeyTests(HandlerTestCase):
    def publish(self, conn_id, pubkey=None, wrapped=None):
        return self.send(conn_id, "KEY_PUBLISH",
                         pubkey=pubkey or make_pubkey(),
                         wrapped_privkey=wrapped or make_wrapped())

    def test_fetch_before_publish_is_null(self):
        self.register("c1", "alice")
        reply = self.send("c1", "KEY_FETCH")
        self.assertEqual(reply["action"], "KEY_BUNDLE")
        self.assertIsNone(reply["pubkey"])
        self.assertIsNone(reply["wrapped_privkey"])

    def test_publish_then_fetch(self):
        self.register("c1", "alice")
        pubkey, wrapped = make_pubkey(), make_wrapped(extra="dropped")
        reply = self.publish("c1", pubkey, wrapped)
        self.assertEqual(reply["action"], "KEY_OK")
        self.assertEqual(reply["req_id"], "r-KEY_PUBLISH")

        bundle = self.send("c1", "KEY_FETCH")
        self.assertEqual(bundle["pubkey"], pubkey)
        del wrapped["extra"]
        self.assertEqual(bundle["wrapped_privkey"], wrapped)

    def test_has_key_flags_update(self):
        self.register("c1", "alice")
        room_id = self.create_room("c1")["room_id"]
        self.publish("c1")
        state = self.send("c1", "GET_ROOM", room_id=room_id)
        self.assertTrue(state["members"][0]["has_key"])
        handlers._sessions.clear()
        login = self.send("c9", "LOGIN", username="alice",
                          password="password123")
        self.assertTrue(login["user"]["has_key"])

    def test_same_pubkey_can_be_rewrapped(self):
        """Passphrase change: same public key, new wrapping."""
        self.register("c1", "alice")
        pubkey = make_pubkey()
        self.publish("c1", pubkey)
        new_wrapped = make_wrapped(iters=300_000)
        self.assertEqual(self.publish("c1", pubkey, new_wrapped)["action"],
                         "KEY_OK")
        self.assertEqual(self.send("c1", "KEY_FETCH")["wrapped_privkey"],
                         new_wrapped)

    def test_different_pubkey_is_refused(self):
        self.register("c1", "alice")
        pubkey = make_pubkey()
        self.publish("c1", pubkey)
        self.assertError(self.publish("c1"), "KEY_EXISTS")
        self.assertEqual(self.send("c1", "KEY_FETCH")["pubkey"], pubkey)

    def test_only_own_keys_are_returned(self):
        self.register("c1", "alice")
        self.register("c2", "bob")
        self.publish("c1")
        self.assertIsNone(self.send("c2", "KEY_FETCH")["pubkey"])

    def test_needs_login(self):
        self.assertError(self.send("c1", "KEY_FETCH"), "NOT_AUTHENTICATED")

    def test_bad_pubkey(self):
        self.register("c1", "alice")
        for bad in (b64(b"\x04" + os.urandom(63)),      
                    b64(b"\x02" + os.urandom(64)),    
                    b64(b"\x04" + os.urandom(64)).rstrip("="),  
                    "not base64!", 123, ""):
            with self.subTest(pubkey=bad):
                reply = self.send("c1", "KEY_PUBLISH", pubkey=bad,
                                  wrapped_privkey=make_wrapped())
                self.assertError(reply, "BAD_FIELD")
                self.assertIn("pubkey", reply["message"])

    def test_bad_wrapped_privkey(self):
        self.register("c1", "alice")
        for override in ({"salt": b64(os.urandom(8))},
                         {"iv": b64(os.urandom(16))},
                         {"iters": 1000}, {"iters": "210000"},
                         {"iters": True}, {"ciphertext": b64(b"x")},
                         {"ciphertext": "A" * 5000}, {"salt": None}):
            with self.subTest(override=override):
                reply = self.publish("c1", wrapped=make_wrapped(**override))
                self.assertError(reply, "BAD_FIELD")
                self.assertIn("wrapped_privkey", reply["message"])
        self.assertError(self.send("c1", "KEY_PUBLISH", pubkey=make_pubkey(),
                                   wrapped_privkey="x"), "BAD_FIELD")
        self.assertIsNone(self.send("c1", "KEY_FETCH")["pubkey"])


class SyncTests(HandlerTestCase):
    def run(self, result=None):

        def load(*names):
            return db if names[0] == "db" else self.reg
        with patch.object(sync_service, "_load_module", side_effect=load):
            return super().run(result)

    def add_message(self, room_id, channel_key, seq, sender_id, body,
                    iv=None):
        db.get_conn().execute(
            "INSERT INTO messages (room_id, channel_key, seq, sender_id, iv,"
            " body, ts, client_msg_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (room_id, channel_key, seq, sender_id, iv, body,
             "2026-12-01T18:30:05Z", f"m-{channel_key}-{seq}"))

    def setup_room(self):
        self.alice = self.register("c1", "alice")
        self.bob = self.register("c2", "bob")
        self.carol = self.register("c3", "carol")
        state = self.create_room("c1")
        self.room_id = state["room_id"]
        self.send("c2", "JOIN_ROOM", code=state["code"])
        self.send("c3", "JOIN_ROOM", code=state["code"])
        conn = db.get_conn()
        for santa, recipient, key in ((self.alice, self.bob, "P:ab"),
                                      (self.bob, self.carol, "P:bc"),
                                      (self.carol, self.alice, "P:ca")):
            conn.execute(
                "INSERT INTO assignments (room_id, santa_id, recipient_id,"
                " pair_key) VALUES (?, ?, ?, ?)",
                (self.room_id, santa, recipient, key))
        conn.execute("UPDATE rooms SET drawn = 1 WHERE id = ?",
                     (self.room_id,))

    def sync(self, conn_id, cursors=None, room_id=None):
        before = len(self.reg.to_conn.get(conn_id, []))
        handlers.handle_message(self.reg.user_of.get(conn_id), conn_id,
                                json.dumps({
                                    "v": 1, "action": "SYNC", "req_id": "s1",
                                    "room_id": room_id or self.room_id,
                                    "cursors": cursors or {}}))
        return self.reg.to_conn[conn_id][before:]

    def test_user_channels(self):
        self.setup_room()
        self.assertEqual(db.user_channels(self.bob, self.room_id), [
            {"channel": "GROUP", "channel_key": "GROUP", "role": None},
            {"channel": "TO_RECIPIENT", "channel_key": "P:bc",
             "role": "SANTA"},
            {"channel": "TO_SANTA", "channel_key": "P:ab",
             "role": "RECIPIENT"},
        ])
        outsider = self.register("c4", "dave")
        self.assertEqual(db.user_channels(outsider, self.room_id), [])

    def test_user_channels_before_draw_is_group_only(self):
        self.register("c1", "alice")
        room_id = self.create_room("c1")["room_id"]
        user = self.reg.user_of["c1"]
        self.assertEqual([c["channel"] for c in
                          db.user_channels(user, room_id)], ["GROUP"])

    def test_get_messages_after(self):
        self.setup_room()
        for seq in range(1, 6):
            self.add_message(self.room_id, "GROUP", seq, self.alice, f"g{seq}")
        rows = db.get_messages_after(self.room_id, "GROUP", 2, 2)
        self.assertEqual([r["seq"] for r in rows], [3, 4])
        self.assertEqual(rows[0]["sender_name"], "Alice")
        self.assertEqual(rows[0]["body"], "g3")

    def test_private_rows_have_no_name(self):
        self.setup_room()
        self.add_message(self.room_id, "P:ab", 1, self.alice, "Y2lwaA==",
                         iv="aXZpdml2aXZpdml2")
        row = db.get_messages_after(self.room_id, "P:ab", 0, 10)[0]
        self.assertNotIn("sender_name", row)

    def test_sync_returns_readable_channels_only(self):
        self.setup_room()
        self.add_message(self.room_id, "GROUP", 1, self.carol, "hi all")
        self.add_message(self.room_id, "P:ab", 1, self.alice, "Y2lwaA==",
                         iv="aXZpdml2aXZpdml2")     
        self.add_message(self.room_id, "P:ca", 1, self.carol, "c2VjcmV0",
                         iv="aXZpdml2aXZpdml2")    

        batches = self.sync("c2")                   
        messages = [m for b in batches for m in b["messages"]]
        self.assertTrue(all(b["action"] == "SYNC_BATCH" for b in batches))
        self.assertTrue(all(b["req_id"] == "s1" for b in batches))
        by_channel = {m["channel"]: m for m in messages}
        self.assertEqual(set(by_channel), {"GROUP", "TO_SANTA"})
        self.assertEqual(by_channel["GROUP"]["sender_name"], "Carol")
        self.assertFalse(by_channel["GROUP"]["mine"])
        private = by_channel["TO_SANTA"]
        self.assertEqual(private["ciphertext"], "Y2lwaA==")
        self.assertFalse(private["mine"])
        for forbidden in ("sender_name", "sender_id", "sender",
                          "display_name", "username"):
            self.assertNotIn(forbidden, private)

    def test_sync_mine_flag_and_cursor(self):
        self.setup_room()
        for seq in range(1, 4):
            self.add_message(self.room_id, "GROUP", seq, self.bob, f"g{seq}")
        batches = self.sync("c2", cursors={"GROUP": 1})
        group = [m for b in batches for m in b["messages"]
                 if m["channel"] == "GROUP"]
        self.assertEqual([m["seq"] for m in group], [2, 3])
        self.assertTrue(all(m["mine"] for m in group))

    def test_sync_batches_of_100(self):
        self.setup_room()
        for seq in range(1, 151):
            self.add_message(self.room_id, "GROUP", seq, self.alice, "x")
        batches = [b for b in self.sync("c1")
                   if any(m["channel"] == "GROUP" for m in b["messages"])]
        self.assertEqual([len(b["messages"]) for b in batches], [100, 50])
        self.assertEqual([b["has_more"] for b in batches], [True, False])

    def test_sync_non_member(self):
        self.setup_room()
        self.register("c4", "dave")
        replies = self.sync("c4")
        self.assertEqual(len(replies), 1)
        self.assertError(replies[0], "NOT_IN_ROOM")

    def test_sync_unknown_room(self):
        self.setup_room()
        self.assertError(self.sync("c1", room_id=999)[0], "ROOM_NOT_FOUND")

    def test_sync_bad_fields_reach_b(self):
        self.setup_room()
        handlers.handle_message(self.alice, "c1", json.dumps(
            {"v": 1, "action": "SYNC", "req_id": "s2", "room_id": "x",
             "cursors": {}}))
        self.assertError(self.reg.to_conn["c1"][-1], "BAD_FIELD")

    def test_sync_needs_login(self):
        reply = self.sync("c9", room_id=1)
        self.assertError(reply[0], "NOT_AUTHENTICATED")


if __name__ == "__main__":
    unittest.main()
