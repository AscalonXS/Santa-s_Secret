from __future__ import annotations
import unittest

try:
   from server.registry import ConnectionRegistry
except ImportError:
   from registry import ConnectionRegistry

class TestConnectionRegistry(unittest.TestCase):
    def test_register_bind_room_and_broadcast(self)-> None:
        reg = ConnectionRegistry()  
        received_alice: list[str] = [] 
        received_bob: list[str] = []  

        reg.register_conn("c1", conn=object(), send_fn=received_alice.append) 
        reg.register_conn("c2", conn=object(), send_fn=received_bob.append)
        reg.bind_user("c1", 101)
        reg.bind_user("c2", 102)
        reg.bind_room("c1", 5)
        reg.bind_room("c2", 5)

        sent_count = reg.broadcast_room(5, {"v": 1, "action": "GROUP_MSG", "text": "hi"})

        self.assertEqual(sent_count, 2)
        self.assertEqual(len(received_alice), 1)
        self.assertEqual(len(received_bob), 1)
        self.assertIn('"text":"hi"', received_alice[0]) 


    def test_dead_connection_is_removed_on_send(self) -> None: 
        reg = ConnectionRegistry()

        def broken_send(_msg: str) -> None:
            raise OSError("socket closed")

        reg.register_conn("dead-1", conn=object(), send_fn=broken_send)
        ok = reg.send_to_conn("dead-1", {"v": 1, "action": "PING"})

        self.assertFalse(ok)
        self.assertFalse(reg.send_to_conn("dead-1", {"v": 1, "action": "PING"})) 


if __name__ == "__main__": 
    unittest.main() 