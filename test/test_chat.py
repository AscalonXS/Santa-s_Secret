import base64
import json
import os
import threading
import unittest
import uuid
from unittest.mock import patch

import db
import handlers
import sync_service
from test_rooms import HandlerTestCase


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def new_id() -> str:
    return str(uuid.uuid4())


IDENTITY_FIELDS = ("sender_name", "sender_id", "sender", "display_name",
                   "username", "user_id")


class ChatTests(HandlerTestCase):
    def setUp(self):
        super().setUp()
        handlers._sent_times.clear()
        self.now = 1000.0
        self.clock = patch.object(handlers, "_clock", lambda: self.now)
        self.clock.start()

    def tearDown(self):
        self.clock.stop()
        handlers._sent_times.clear()
        super().tearDown()

    def setup_room(self, drawn=True):
        self.alice = self.register("c1", "alice")
        self.bob = self.register("c2", "bob")
        self.carol = self.register("c3", "carol")
        state = self.create_room("c1")
        self.room_id = state["room_id"]
        self.send("c2", "JOIN_ROOM", code=state["code"])
        self.send("c3", "JOIN_ROOM", code=state["code"])
        if not drawn:
            return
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
        self.reg.to_user.clear()

    def group(self, conn_id, text="hello", client_msg_id=None, **extra):
        fields = {"room_id": self.room_id, "text": text,
                  "client_msg_id": client_msg_id or new_id(), **extra}
        return self.send(conn_id, "GROUP_SEND", **fields)

    def private(self, conn_id, channel, client_msg_id=None, **extra):
        fields = {"room_id": self.room_id, "channel": channel,
                  "client_msg_id": client_msg_id or new_id(),
                  "iv": b64(os.urandom(12)),
                  "ciphertext": b64(os.urandom(40)), **extra}
        return self.send(conn_id, "CHAT_SEND", **fields)

    def pushes(self, user_id, action):
        return [m for m in self.reg.to_user.get(user_id, [])
                if m["action"] == action]

    def test_group_send_ack_and_push(self):
        self.setup_room()
        cmid = new_id()
        ack = self.group("c1", "Hi all", cmid)
        self.assertEqual(ack, {"v": 1, "action": "CHAT_ACK",
                               "req_id": "r-GROUP_SEND",
                               "client_msg_id": cmid, "channel": "GROUP",
                               "seq": 1, "ts": ack["ts"],
                               "duplicate": False})
        self.assertRegex(ack["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        for user in (self.bob, self.carol):
            [push] = self.pushes(user, "GROUP_MSG")
            self.assertEqual(push["req_id"], None)
            self.assertEqual(push["room_id"], self.room_id)
            self.assertEqual(push["channel"], "GROUP")
            self.assertEqual(push["seq"], 1)
            self.assertEqual(push["sender_name"], "Alice")
            self.assertEqual(push["text"], "Hi all")
            self.assertFalse(push["mine"])
        self.assertEqual(self.pushes(self.alice, "GROUP_MSG"), [])
        self.assertEqual(self.group("c2", "second")["seq"], 2)

    def test_group_works_before_draw(self):
        self.setup_room(drawn=False)
        self.assertEqual(self.group("c1")["action"], "CHAT_ACK")

    def test_group_duplicate(self):
        self.setup_room()
        cmid = new_id()
        first = self.group("c1", "once", cmid)
        second = self.group("c1", "once", cmid)
        self.assertTrue(second["duplicate"])
        self.assertEqual((second["seq"], second["ts"]),
                         (first["seq"], first["ts"]))
        self.assertEqual(len(self.pushes(self.bob, "GROUP_MSG")), 1)
        count = db.get_conn().execute(
            "SELECT COUNT(*) FROM messages").fetchone()[0]
        self.assertEqual(count, 1)

    def test_same_client_msg_id_from_two_users_is_not_duplicate(self):
        self.setup_room()
        cmid = new_id()
        self.group("c1", "a", cmid)
        self.assertFalse(self.group("c2", "b", cmid)["duplicate"])

    def test_group_errors(self):
        self.setup_room()
        self.assertError(self.group("c1", "x" * 1001), "TOO_LONG")
        self.assertEqual(self.group("c1", "x" * 1000)["action"], "CHAT_ACK")
        self.assertError(self.group("c1", ""), "BAD_FIELD")
        self.assertError(self.group("c1", 5), "BAD_FIELD")
        for bad in ("abc", "not-a-uuid-not-a-uuid-not-a-uuid-xx", 7):
            with self.subTest(client_msg_id=bad):
                self.assertError(self.group("c1", client_msg_id=bad),
                                 "BAD_FIELD")
        self.register("c4", "dave")
        self.assertError(self.group("c4"), "NOT_IN_ROOM")
        self.assertError(self.send("c1", "GROUP_SEND", room_id=999,
                                   text="x", client_msg_id=new_id()),
                         "ROOM_NOT_FOUND")

    def test_group_needs_login(self):
        reply = self.send("c9", "GROUP_SEND", room_id=1, text="x",
                          client_msg_id=new_id())
        self.assertError(reply, "NOT_AUTHENTICATED")

    def test_santa_to_recipient(self):
        self.setup_room()
        cmid = new_id()
        ack = self.private("c1", "TO_RECIPIENT", cmid,
                           iv="AAAAAAAAAAAAAAAA", ciphertext=b64(b"c" * 30))
        self.assertEqual(ack["action"], "CHAT_ACK")
        self.assertEqual(ack["channel"], "TO_RECIPIENT")
        self.assertEqual(ack["client_msg_id"], cmid)
        self.assertEqual(ack["seq"], 1)

        [push] = self.pushes(self.bob, "CHAT_MSG")
        self.assertEqual(push["channel"], "TO_SANTA")
        self.assertEqual(push["iv"], "AAAAAAAAAAAAAAAA")
        self.assertEqual(push["ciphertext"], b64(b"c" * 30))
        self.assertFalse(push["mine"])
        self.assertIsNone(push["req_id"])
        for field in IDENTITY_FIELDS:
            self.assertNotIn(field, push)
        self.assertEqual(self.pushes(self.carol, "CHAT_MSG"), [])
        self.assertEqual(self.pushes(self.alice, "CHAT_MSG"), [])

    def test_recipient_to_santa_shares_counter(self):
        self.setup_room()
        self.private("c1", "TO_RECIPIENT")
        ack = self.private("c2", "TO_SANTA")
        self.assertEqual(ack["seq"], 2)
        [push] = self.pushes(self.alice, "CHAT_MSG")
        self.assertEqual(push["channel"], "TO_RECIPIENT")
        self.assertEqual(push["seq"], 2)

    def test_counters_are_separate(self):
        self.setup_room()
        self.group("c1")
        self.group("c1")
        self.assertEqual(self.private("c1", "TO_RECIPIENT")["seq"], 1)
        self.assertEqual(self.private("c2", "TO_RECIPIENT")["seq"], 1)
        self.assertEqual(self.group("c3")["seq"], 3)

    def test_database_holds_only_ciphertext(self):
        self.setup_room()
        ciphertext = b64(os.urandom(40))
        self.private("c1", "TO_RECIPIENT", ciphertext=ciphertext)
        row = db.get_conn().execute(
            "SELECT channel_key, body, iv FROM messages").fetchone()
        self.assertEqual(row["channel_key"], "P:ab")
        self.assertEqual(row["body"], ciphertext)
        self.assertIsNotNone(row["iv"])

    def test_private_duplicate(self):
        self.setup_room()
        cmid = new_id()
        self.private("c1", "TO_RECIPIENT", cmid)
        again = self.private("c1", "TO_RECIPIENT", cmid)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["seq"], 1)
        self.assertEqual(len(self.pushes(self.bob, "CHAT_MSG")), 1)

    def test_private_before_draw(self):
        self.setup_room(drawn=False)
        self.assertError(self.private("c1", "TO_RECIPIENT"), "NOT_DRAWN")

    def test_private_errors(self):
        self.setup_room()
        self.assertError(self.private("c1", "GROUP"), "BAD_FIELD")
        self.assertError(self.private("c1", "TO_SANTA",
                                      iv=b64(os.urandom(16))), "BAD_FIELD")
        self.assertError(self.private("c1", "TO_SANTA", iv="xx"),
                         "BAD_FIELD")
        self.assertError(self.private("c1", "TO_SANTA",
                                      ciphertext=b64(os.urandom(10))),
                         "BAD_FIELD")
        self.assertError(self.private("c1", "TO_SANTA",
                                      ciphertext="not base64!"), "BAD_FIELD")
        self.assertError(self.private("c1", "TO_SANTA",
                                      ciphertext="A" * 4100), "TOO_LONG")
        self.register("c4", "dave")
        self.assertError(self.private("c4", "TO_SANTA"), "NOT_IN_ROOM")

    def test_rate_limit(self):
        self.setup_room()
        for _ in range(15):
            self.assertEqual(self.group("c1")["action"], "CHAT_ACK")
        for _ in range(5):
            self.assertEqual(self.private("c1", "TO_RECIPIENT")["action"],
                             "CHAT_ACK")
        cmid = new_id()
        self.assertError(self.group("c1", client_msg_id=cmid),
                         "RATE_LIMITED")
        self.assertIsNone(db.get_message_by_client_id(self.alice, cmid))
        self.assertEqual(self.group("c2")["action"], "CHAT_ACK")
        self.now += 10
        self.assertEqual(self.group("c1", client_msg_id=cmid)["action"],
                         "CHAT_ACK")

    def test_duplicate_is_not_rate_limited(self):
        self.setup_room()
        cmid = new_id()
        self.group("c1", client_msg_id=cmid)
        for _ in range(19):
            self.group("c1")
        self.assertTrue(self.group("c1", client_msg_id=cmid)["duplicate"])

    def test_sync_after_chat(self):
        self.setup_room()
        self.group("c1", "hi")
        self.private("c1", "TO_RECIPIENT")
        self.private("c2", "TO_SANTA")

        def load(*names):
            return db if names[0] == "db" else self.reg
        with patch.object(sync_service, "_load_module", side_effect=load):
            handlers.handle_message(self.bob, "c2", json.dumps(
                {"v": 1, "action": "SYNC", "req_id": "s", "cursors": {},
                 "room_id": self.room_id}))
        batches = [m for m in self.reg.to_conn["c2"]
                   if m["action"] == "SYNC_BATCH"]
        messages = [m for b in batches for m in b["messages"]]
        private = [m for m in messages if m["channel"] == "TO_SANTA"]
        self.assertEqual([(m["seq"], m["mine"]) for m in private],
                         [(1, False), (2, True)])
        self.assertEqual([m["text"] for m in messages
                          if m["channel"] == "GROUP"], ["hi"])

    def test_concurrent_inserts_have_no_gaps(self):
        self.setup_room()
        errors = []

        def worker(sender):
            try:
                for _ in range(25):
                    db.insert_message(self.room_id, "GROUP", sender, None,
                                      "x", new_id())
            except Exception as exc:
                errors.append(exc)
            finally:
                db.close_conn()

        threads = [threading.Thread(target=worker, args=(user,))
                   for user in (self.alice, self.bob, self.carol,
                                self.alice)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        seqs = [r[0] for r in db.get_conn().execute(
            "SELECT seq FROM messages WHERE channel_key = 'GROUP'"
            " ORDER BY seq")]
        self.assertEqual(seqs, list(range(1, 101)))


if __name__ == "__main__":
    unittest.main()
