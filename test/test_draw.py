import json
import unittest
import uuid

import db
import draw
import handlers
from test_keys_sync import make_pubkey, make_wrapped
from test_rooms import HandlerTestCase


class MakeAssignmentsTests(unittest.TestCase):
    def test_1000_runs_for_3_to_20_players(self):
        for n in range(3, 21):
            players = list(range(100, 100 + n))
            for _ in range(1000):
                pairs = draw.make_assignments(players)
                santas = [s for s, _, _ in pairs]
                recipients = [r for _, r, _ in pairs]
                self.assertTrue(all(s != r for s, r, _ in pairs))
                self.assertEqual(sorted(santas), players)
                self.assertEqual(sorted(recipients), players)

    def test_one_single_cycle(self):
        for n in range(3, 21):
            pairs = draw.make_assignments(list(range(n)))
            gives_to = {s: r for s, r, _ in pairs}
            seen, current = set(), 0
            while current not in seen:
                seen.add(current)
                current = gives_to[current]
            self.assertEqual(len(seen), n)

    def test_pair_keys(self):
        pairs = draw.make_assignments(list(range(20)))
        keys = [k for _, _, k in pairs]
        self.assertEqual(len(set(keys)), 20)
        self.assertTrue(all(k.startswith("P:") and len(k) == 18
                            for k in keys))

    def test_order_is_random(self):
        players = list(range(10))
        results = {tuple(s for s, _, _ in draw.make_assignments(players))
                   for _ in range(50)}
        self.assertGreater(len(results), 1)

    def test_rejects_bad_input(self):
        for players in ([], [1], [1, 2], [1, 1, 2]):
            with self.subTest(players=players):
                with self.assertRaises(ValueError):
                    draw.make_assignments(players)


class DrawHandlerTests(HandlerTestCase):
    NAMES = ("alice", "bob", "carol", "dave")

    def setup_room(self, count=4, with_keys=True):
        self.users, self.pubkeys = {}, {}
        for i, name in enumerate(self.NAMES[:count]):
            conn_id = f"c{i + 1}"
            self.users[name] = self.register(conn_id, name)
            if with_keys:
                pubkey = make_pubkey()
                self.pubkeys[self.users[name]] = pubkey
                self.send(conn_id, "KEY_PUBLISH", pubkey=pubkey,
                          wrapped_privkey=make_wrapped())
        state = self.create_room("c1")
        self.room_id, self.code = state["room_id"], state["code"]
        for i in range(1, count):
            self.send(f"c{i + 1}", "JOIN_ROOM", code=self.code)
        self.send("c2", "SET_PROFILE", room_id=self.room_id, gender="male",
                  wishlist=["tea", "book"], wishnot=["socks"])
        self.reg.to_user.clear()

    def do_draw(self, conn_id="c1"):
        return self.send(conn_id, "DRAW", room_id=self.room_id)

    def assignments(self):
        result = {}
        for user_id, pushes in self.reg.to_user.items():
            found = [p for p in pushes if p["action"] == "ASSIGNMENT"]
            self.assertEqual(len(found), 1)
            result[user_id] = found[0]
        return result

    def name_of(self, user_id):
        return db.get_user_by_id(user_id)["display_name"]

    def test_draw_ok_reply_has_no_pairings(self):
        self.setup_room()
        reply = self.do_draw()
        self.assertEqual(reply, {"v": 1, "action": "DRAW_OK",
                                 "req_id": "r-DRAW", "drawn": True})

    def test_every_member_gets_one_assignment(self):
        self.setup_room()
        self.do_draw()
        pushed = self.assignments()
        self.assertEqual(set(pushed), set(self.users.values()))
        rows = db.get_conn().execute(
            "SELECT santa_id, recipient_id, pair_key FROM assignments"
            " WHERE room_id = ?", (self.room_id,)).fetchall()
        gives_to = {r["santa_id"]: r for r in rows}
        receives_from = {r["recipient_id"]: r for r in rows}
        for user_id, push in pushed.items():
            recipient_id = gives_to[user_id]["recipient_id"]
            santa_id = receives_from[user_id]["santa_id"]
            self.assertEqual(push["req_id"], None)
            self.assertEqual(push["room_id"], self.room_id)
            self.assertEqual(push["recipient"]["display_name"],
                             self.name_of(recipient_id))
            self.assertEqual(push["recipient_pubkey"],
                             self.pubkeys[recipient_id])
            self.assertEqual(push["santa_pubkey"], self.pubkeys[santa_id])
            self.assertEqual(push["channels"], {
                "TO_RECIPIENT": gives_to[user_id]["pair_key"],
                "TO_SANTA": receives_from[user_id]["pair_key"]})

    def test_recipient_never_learns_santa(self):
        self.setup_room()
        self.do_draw()
        rows = db.get_conn().execute(
            "SELECT santa_id, recipient_id FROM assignments").fetchall()
        santa_of = {r["recipient_id"]: r["santa_id"] for r in rows}
        for user_id, push in self.assignments().items():
            santa_id = santa_of[user_id]
            raw = json.dumps(push)
            self.assertNotIn(self.name_of(santa_id), raw)
            self.assertNotIn(db.get_user_by_id(santa_id)["username"], raw)
            self.assertEqual(set(push), {"v", "action", "req_id", "room_id",
                                         "recipient", "recipient_pubkey",
                                         "santa_pubkey", "channels"})
            self.assertEqual(set(push["recipient"]),
                             {"display_name", "gender", "wishlist",
                              "wishnot"})

    def test_santa_sees_recipient_profile(self):
        self.setup_room()
        self.do_draw()
        santa_push = next(p for p in self.assignments().values()
                          if p["recipient"]["display_name"] == "Bob")
        self.assertEqual(santa_push["recipient"], {
            "display_name": "Bob", "gender": "male",
            "wishlist": ["tea", "book"], "wishnot": ["socks"]})
        empty = next(p for p in self.assignments().values()
                     if p["recipient"]["display_name"] == "Carol")
        self.assertEqual(empty["recipient"], {
            "display_name": "Carol", "gender": None, "wishlist": [],
            "wishnot": []})

    def test_get_assignment_matches_push(self):
        self.setup_room()
        self.do_draw()
        pushed = self.assignments()
        for i, name in enumerate(self.NAMES):
            reply = self.send(f"c{i + 1}", "GET_ASSIGNMENT",
                              room_id=self.room_id)
            push = pushed[self.users[name]]
            self.assertEqual(reply["action"], "ASSIGNMENT")
            self.assertEqual(reply["req_id"], "r-GET_ASSIGNMENT")
            self.assertEqual({**reply, "req_id": None}, push)

    def test_get_assignment_before_draw(self):
        self.setup_room()
        self.assertError(self.send("c1", "GET_ASSIGNMENT",
                                   room_id=self.room_id), "NOT_DRAWN")

    def test_only_organizer(self):
        self.setup_room()
        self.assertError(self.do_draw("c2"), "NOT_ORGANIZER")
        self.assertFalse(db.get_room(self.room_id)["drawn"])

    def test_need_three_players(self):
        self.setup_room(count=2)
        self.assertError(self.do_draw(), "NEED_MORE_PLAYERS")

    def test_missing_keys_lists_names(self):
        self.setup_room(with_keys=False)
        self.send("c1", "KEY_PUBLISH", pubkey=make_pubkey(),
                  wrapped_privkey=make_wrapped())
        reply = self.do_draw()
        self.assertError(reply, "MISSING_KEY")
        self.assertIn("Bob, Carol, Dave", reply["message"])
        self.assertNotIn(str(self.users["bob"]), reply["message"])
        self.assertEqual(db.get_conn().execute(
            "SELECT COUNT(*) FROM assignments").fetchone()[0], 0)

    def test_draw_only_once(self):
        self.setup_room()
        self.do_draw()
        self.assertError(self.do_draw(), "ALREADY_DRAWN")
        self.assertEqual(db.get_conn().execute(
            "SELECT COUNT(*) FROM assignments").fetchone()[0], 4)

    def test_room_is_locked_after_draw(self):
        self.setup_room(count=3)
        self.do_draw()
        self.register("c9", "eve")
        self.assertError(self.send("c9", "JOIN_ROOM", code=self.code),
                         "ALREADY_DRAWN")
        self.assertError(self.send("c1", "SET_BUDGET", room_id=self.room_id,
                                   budget=99), "ALREADY_DRAWN")
        self.assertTrue(self.send("c1", "GET_ROOM",
                                  room_id=self.room_id)["drawn"])

    def test_non_member(self):
        self.setup_room()
        self.register("c9", "eve")
        self.assertError(self.do_draw("c9"), "NOT_IN_ROOM")
        self.assertError(self.send("c9", "GET_ASSIGNMENT",
                                   room_id=self.room_id), "NOT_IN_ROOM")

    def test_private_chat_after_real_draw(self):
        self.setup_room()
        self.do_draw()
        alice = self.users["alice"]
        push = self.assignments()[alice]
        recipient = next(u for u, p in self.assignments().items()
                         if p["channels"]["TO_SANTA"]
                         == push["channels"]["TO_RECIPIENT"])
        self.reg.to_user.clear()
        handlers._sent_times.clear()
        ack = self.send("c1", "CHAT_SEND", room_id=self.room_id,
                        channel="TO_RECIPIENT",
                        client_msg_id=str(uuid.uuid4()),
                        iv="AAAAAAAAAAAAAAAA",
                        ciphertext="Y2lwaGVydGV4dGNpcGhlcnRleHQ=")
        self.assertEqual(ack["action"], "CHAT_ACK")
        self.assertEqual(list(self.reg.to_user), [recipient])
        self.assertEqual(self.reg.to_user[recipient][0]["channel"],
                         "TO_SANTA")
        channels = {c["channel"]: c["channel_key"]
                    for c in db.user_channels(alice, self.room_id)}
        self.assertEqual(channels["TO_RECIPIENT"],
                         push["channels"]["TO_RECIPIENT"])
        self.assertEqual(channels["TO_SANTA"], push["channels"]["TO_SANTA"])


if __name__ == "__main__":
    unittest.main()
