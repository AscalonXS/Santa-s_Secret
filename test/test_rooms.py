
import json
import os
import tempfile
import unittest

import config
import db
import handlers


class FakeRegistry:


    def __init__(self):
        self.user_of: dict[str, int] = {}
        self.room_of: dict[str, int] = {}
        self.to_conn: dict[str, list[dict]] = {}
        self.to_user: dict[int, list[dict]] = {}

    def bind_user(self, conn_id, user_id):
        self.user_of[conn_id] = user_id

    def bind_room(self, conn_id, room_id):
        self.room_of[conn_id] = room_id

    def send_to_conn(self, conn_id, obj):

        self.to_conn.setdefault(conn_id, []).append(json.loads(json.dumps(obj)))
        return True

    def send_to_user(self, user_id, obj):
        self.to_user.setdefault(user_id, []).append(json.loads(json.dumps(obj)))
        return 1


class HandlerTestCase(unittest.TestCase):


    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config.DB_PATH = os.path.join(self.tmp.name, "test.db")
        db.init_db()
        self.reg = FakeRegistry()
        handlers.registry = self.reg
        handlers._sessions.clear()

    def tearDown(self):
        db.close_conn()
        handlers.registry = None
        handlers._sessions.clear()
        self.tmp.cleanup()


    def send(self, conn_id, action, **fields):
        """Send one request as B would and return the direct reply."""
        msg = {"v": 1, "action": action, "req_id": f"r-{action}", **fields}
        handlers.handle_message(self.reg.user_of.get(conn_id), conn_id,
                                json.dumps(msg))
        return self.reg.to_conn[conn_id][-1]

    def register(self, conn_id, username, display_name=None):
        reply = self.send(conn_id, "REGISTER", username=username,
                          password="password123",
                          display_name=display_name or username.title())
        self.assertEqual(reply["action"], "AUTH_OK")
        return reply["user"]["id"]

    def create_room(self, conn_id, **fields):
        fields.setdefault("name", "Class Party")
        fields.setdefault("budget", 20)
        return self.send(conn_id, "CREATE_ROOM", **fields)

    def assertError(self, reply, code):
        self.assertEqual(reply["action"], "ERROR", reply)
        self.assertEqual(reply["code"], code, reply)



class RoomTests(HandlerTestCase):


    def test_create_room(self):
        alice = self.register("c1", "alice")
        reply = self.create_room("c1")
        self.assertEqual(reply["action"], "ROOM_STATE")
        self.assertEqual(reply["req_id"], "r-CREATE_ROOM")
        self.assertEqual(reply["name"], "Class Party")
        self.assertEqual(reply["budget"], 20)
        self.assertEqual(reply["currency"], "USD")
        self.assertFalse(reply["drawn"])
        self.assertTrue(reply["is_organizer"])
        self.assertRegex(reply["code"], r"^[A-HJ-NP-Z2-9]{6}$")
        self.assertEqual(reply["members"], [
            {"display_name": "Alice", "has_profile": False, "has_key": False}])
        self.assertEqual(self.reg.room_of["c1"], reply["room_id"])

        self.assertEqual(db.list_user_rooms(alice), [{
            "room_id": reply["room_id"], "name": "Class Party",
            "is_organizer": True, "drawn": False}])

    def test_create_room_currency(self):
        self.register("c1", "alice")
        self.assertEqual(self.create_room("c1", currency="eur")["currency"],
                         "EUR")
        self.assertError(self.create_room("c1", currency="EURO"), "BAD_FIELD")

    def test_create_room_bad_fields(self):
        self.register("c1", "alice")
        for fields in ({"name": ""}, {"name": "x" * 41}, {"budget": 0},
                       {"budget": 1_000_001}, {"budget": True},
                       {"budget": "20"}, {"budget": 2.5}):
            with self.subTest(fields=fields):
                self.assertError(self.create_room("c1", **fields), "BAD_FIELD")

    def test_create_room_needs_login(self):
        reply = self.send("c1", "CREATE_ROOM", name="X", budget=5)
        self.assertError(reply, "NOT_AUTHENTICATED")

    def test_create_room_retries_taken_code(self):
        self.register("c1", "alice")
        first = self.create_room("c1")
        codes = iter([first["code"], "ABCDEF"])
        original = handlers._new_room_code
        handlers._new_room_code = lambda: next(codes)
        try:
            second = self.create_room("c1")
        finally:
            handlers._new_room_code = original
        self.assertEqual(second["code"], "ABCDEF")



    def test_join_room_pushes_state_to_others(self):
        alice = self.register("c1", "alice")
        bob = self.register("c2", "bob")
        code = self.create_room("c1")["code"]

        reply = self.send("c2", "JOIN_ROOM", code=code.lower())
        self.assertEqual(reply["action"], "ROOM_STATE")
        self.assertFalse(reply["is_organizer"])
        self.assertEqual([m["display_name"] for m in reply["members"]],
                         ["Alice", "Bob"])

        pushes = self.reg.to_user[alice]
        self.assertEqual(len(pushes), 1)
        self.assertEqual(pushes[0]["action"], "ROOM_STATE")
        self.assertIsNone(pushes[0]["req_id"])
        self.assertTrue(pushes[0]["is_organizer"])   
        self.assertNotIn(bob, self.reg.to_user)     

    def test_join_room_twice_is_harmless(self):
        alice = self.register("c1", "alice")
        self.register("c2", "bob")
        code = self.create_room("c1")["code"]
        self.send("c2", "JOIN_ROOM", code=code)
        reply = self.send("c2", "JOIN_ROOM", code=code)
        self.assertEqual(reply["action"], "ROOM_STATE")
        self.assertEqual(len(reply["members"]), 2)
        self.assertEqual(len(self.reg.to_user[alice]), 1)  

    def test_join_room_errors(self):
        self.register("c1", "alice")
        self.assertError(self.send("c1", "JOIN_ROOM", code="ZZZZZZ"),
                         "ROOM_NOT_FOUND")
        for bad in ("ABC", "ABCDE0", "ABCDEI", 123456):
            with self.subTest(code=bad):
                self.assertError(self.send("c1", "JOIN_ROOM", code=bad),
                                 "BAD_FIELD")

    def test_join_after_draw_is_refused(self):
        self.register("c1", "alice")
        self.register("c2", "bob")
        state = self.create_room("c1")
        db.get_conn().execute("UPDATE rooms SET drawn = 1 WHERE id = ?",
                              (state["room_id"],))
        self.assertError(self.send("c2", "JOIN_ROOM", code=state["code"]),
                         "ALREADY_DRAWN")



    def test_get_room(self):
        self.register("c1", "alice")
        self.register("c2", "bob")
        room_id = self.create_room("c1")["room_id"]
        self.assertEqual(self.send("c1", "GET_ROOM", room_id=room_id)["action"],
                         "ROOM_STATE")
        self.assertError(self.send("c2", "GET_ROOM", room_id=room_id),
                         "NOT_IN_ROOM")
        self.assertError(self.send("c1", "GET_ROOM", room_id=999),
                         "ROOM_NOT_FOUND")
        self.assertError(self.send("c1", "GET_ROOM", room_id="1"), "BAD_FIELD")

    def test_room_state_leaks_nothing(self):
        self.register("c1", "alice")
        reply = self.create_room("c1")
        for member in reply["members"]:
            self.assertEqual(set(member),
                             {"display_name", "has_profile", "has_key"})


    def test_set_budget(self):
        self.register("c1", "alice")
        bob = self.register("c2", "bob")
        state = self.create_room("c1")
        self.send("c2", "JOIN_ROOM", code=state["code"])

        reply = self.send("c1", "SET_BUDGET", room_id=state["room_id"],
                          budget=50)
        self.assertEqual(reply["budget"], 50)
        self.assertEqual(self.reg.to_user[bob][-1]["budget"], 50)

        self.assertError(self.send("c2", "SET_BUDGET",
                                   room_id=state["room_id"], budget=10),
                         "NOT_ORGANIZER")

    def test_set_budget_locked_after_draw(self):
        self.register("c1", "alice")
        state = self.create_room("c1")
        db.get_conn().execute("UPDATE rooms SET drawn = 1 WHERE id = ?",
                              (state["room_id"],))
        self.assertError(self.send("c1", "SET_BUDGET",
                                   room_id=state["room_id"], budget=10),
                         "ALREADY_DRAWN")
        self.assertEqual(db.get_room(state["room_id"])["budget"], 20)



    def test_set_profile(self):
        alice = self.register("c1", "alice")
        room_id = self.create_room("c1")["room_id"]
        reply = self.send("c1", "SET_PROFILE", room_id=room_id,
                          gender="female", wishlist=["book", "чай"],
                          wishnot=["socks"])
        self.assertEqual(reply["action"], "PROFILE_OK")
        self.assertEqual(reply["room_id"], room_id)

        row = db.get_conn().execute(
            "SELECT gender, wishlist_json, wishnot_json FROM members"
            " WHERE room_id = ? AND user_id = ?", (room_id, alice)).fetchone()
        self.assertEqual(row["gender"], "female")
        self.assertEqual(json.loads(row["wishlist_json"]), ["book", "чай"])
        self.assertEqual(json.loads(row["wishnot_json"]), ["socks"])
        state = self.send("c1", "GET_ROOM", room_id=room_id)
        self.assertTrue(state["members"][0]["has_profile"])

    def test_set_profile_bad_fields(self):
        self.register("c1", "alice")
        room_id = self.create_room("c1")["room_id"]
        good = {"room_id": room_id, "gender": "male", "wishlist": [],
                "wishnot": []}
        for field, value in (("gender", "robot"), ("gender", None),
                             ("wishlist", ["x"] * 11), ("wishlist", [""]),
                             ("wishlist", ["x" * 101]), ("wishnot", "socks"),
                             ("wishnot", [1])):
            with self.subTest(field=field, value=value):
                reply = self.send("c1", "SET_PROFILE",
                                  **{**good, field: value})
                self.assertError(reply, "BAD_FIELD")
                self.assertIn(field, reply["message"])

    def test_set_profile_needs_membership(self):
        self.register("c1", "alice")
        self.register("c2", "bob")
        room_id = self.create_room("c1")["room_id"]
        reply = self.send("c2", "SET_PROFILE", room_id=room_id,
                          gender="male", wishlist=[], wishnot=[])
        self.assertError(reply, "NOT_IN_ROOM")


if __name__ == "__main__":
    unittest.main()
