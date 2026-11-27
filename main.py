from __future__ import annotations
from dataclasses import dataclass
import threading
from typing import Any, Callable, Optional

SendCallable = Callable[[Any], None]

@dataclass
class ClientConnection:
    user_id: str
    room_id: str
    conn: Any
    send_fn: SendCallable

class ConnectionRegistry:
    def __init__(self)->None:
        self._lock = threading.Lock()
        self._by_user: dict[str, ClientConnection] = {}
        self._rooms: dict[str, set[str]] = {}

    def registers(
            self,
            user_id: str,
            room_id: str,
            conn: Any,
            send_fn: SendCallable
    )->None:
        with self._lock:
            old = self._by_user.get(user_id)
            if old is not None and old.room_id in self._rooms:
                self._rooms[old.room_id].discard(user_id)
                if not self._rooms[old.room_id]:
                    del self._rooms[old.room_id]

            self._by_user[user_id] = ClientConnection(
                user_id = user_id,
                room_id = room_id,
                conn = conn,
                send_fn = send_fn,
            )

            self._rooms.setdefault(room_id, set().add(user_id))
    def unregister(self, user_id: str)-> Optional[ClientConnection]:
        with self._lock:
            client = self._by_user.pop(user_id, None)
            if client is not None and client.room_id in self.rooms:
                self.rooms[client.room_id].discard(user_id)
                if not self._rooms[client.room_id]:
                    del self._rooms[client.room_id]
            return client
    
    def get_user(self, user_id: str) -> Optional[ClientConnection]:
        with self._lock:
            return self._by_user.get(user_id)
    def list_room_users(self, room_id: str) -> list[str]:
        with self._lock:
            return list(self._rooms.get(room_id,()))
    
    def send_to_user(self, user_id: str, playload: Any)->bool:
        with self._lock:
            client = self._by_user.get(user_id)
            if client is None:
                return False
            send_fn = client.send_fn
        try:
            send_fn(playload)
            return True
        except Exception:
            self.unregister(user_id)
            return False
    
    def broadcast_room(
            self,
            room_id: str,
            playload: Any,
            exclude_user_id: Optional[str] = None,
    )->list[str]:
        '''TODO: talk with B and C about playload format and rules for GROUP chat in CONTRACT.md'''

        with self._lock:
            user_id = list(self._rooms.get(room_id, ()))
            targets = [
                (uid, self._by_user[uid].send_fn)
                for uid in user_id
                if uid != exclude_user_id and uid in self._by_user
            ]
        failed_users: list[str] = []
        for uid, send_fn in targets:
            try:
                send_fn(playload)
            except Exception:
                self.unregister(uid)
                failed_users.append(uid)
        return failed_users