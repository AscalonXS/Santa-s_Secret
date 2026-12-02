from __future__ import annotations
from dataclasses import dataclass, field
import json
import threading
from typing import Any, Callable, Optional

SendCallable = Callable[[str], None]

@dataclass
class ClientConnection:
    conn_id: str
    conn: Any
    send_fn: SendCallable
    user_id: Optional[int] = None 
    room_id: Optional[int] = None
    write_lock: threading.Lock = field(default_factory=threading.Lock)

class ConnectionRegistry:
    def __init__(self)->None:
        self._lock = threading.Lock()
        self._by_conn: dict[str, ClientConnection] = {}
        self._user_conns: dict[int, set[str]] = {}
        self._room_conns: dict[int, set[str]] = {}

    def register_conn(self,conn_id: str, conn: Any, send_fn: SendCallable)->None:
        with self._lock:
            self._by_conn[conn_id] = ClientConnection(
                conn_id = conn_id,
                conn = conn,
                send_fn=send_fn
            )

    def bind_user(self, conn_id: str, user_id: int) -> None:
        with self._lock:
            client = self._by_conn.get(conn_id)
            if client is None:
                return
            
            if client.user_id is not None and client.user_id != user_id:
                old_set = self._user_conns.get(client.user_id)
                if old_set is not None:
                    old_set.discard(conn_id)
                    if not old_set:
                        del self._user_conns[client.user_id]
            
            client.user_id = user_id
            self._user_conns.setdefault(user_id, set()).add(conn_id)
    
    def unbind_user(self, conn_id: str) -> None:
        with self._lock:
            client = self._by_conn.get(conn_id)
            if client is None:
                return
            for mapping, key in ((self._user_conns, client.user_id),
                                 (self._room_conns, client.room_id)):
                if key is not None and key in mapping:
                    mapping[key].discard(conn_id)
                    if not mapping[key]:
                        del mapping[key]
            client.user_id = None
            client.room_id = None

    def bind_room(self, conn_id: str, room_id: int) -> None:
        with self._lock:
            client = self._by_conn.get(conn_id)
            if client is None:
                return
            old_room_id = client.room_id
            if old_room_id is not None and old_room_id != room_id:
                old_room = self._room_conns.get(client.room_id)
                if old_room is not None:
                    old_room.discard(conn_id)
                    if not old_room:
                        del self._room_conns[old_room_id]

            client.room_id = room_id
            self._room_conns.setdefault(room_id, set()).add(conn_id)

    def unregister(self, conn_id: str)-> Optional[ClientConnection]:
        with self._lock:
            client = self._by_conn.pop(conn_id, None)
            if client is None:
                return None

            if client.user_id is not None and client.user_id in self._user_conns:
                self._user_conns[client.user_id].discard(conn_id)
                if not self._user_conns[client.user_id]:
                    del self._user_conns[client.user_id]

            if client.room_id is not None and client.room_id in self._room_conns:
                self._room_conns[client.room_id].discard(conn_id)
                if not self._room_conns[client.room_id]:
                    del self._room_conns[client.room_id]
            return client
        
    def _send_raw(self, client: ClientConnection, obj: dict[str, Any]) -> bool:
        raw = json.dumps(obj, separators=(",", ":"))
        try:
            with client.write_lock:
                client.send_fn(raw)
            return True
        except Exception:
            self.unregister(client.conn_id)
            return False
    
    def send_to_conn(self, conn_id: str, obj: dict[str, Any]) -> bool:
        with self._lock:
            client = self._by_conn.get(conn_id)
            if client is None:
                return False
        return self._send_raw(client, obj)
    

    def send_to_user(self, user_id: int, obj: dict[str, Any]) -> int:
        with self._lock:
            conn_ids = list(self._user_conns.get(user_id, ()))
            clients = [self._by_conn[cid] for cid in conn_ids if cid in self._by_conn]

        delivered = 0
        for client in clients:
            if self._send_raw(client, obj):
                delivered += 1
        return delivered
        
    def broadcast_room(
            self,
            room_id: int,
            obj: dict[str, Any],
            exclude_user: Optional[int] = None,
    )->int:
        '''TODO: talk with B and C about playload format and rules for GROUP chat in CONTRACT.md'''

        with self._lock:
            conn_ids = list(self._room_conns.get(room_id, ()))
            clients = [self._by_conn[cid]
                       for cid in conn_ids
                        if cid in self._by_conn
                        and (exclude_user is None or self._by_conn[cid].user_id !=exclude_user)]
        
        delivered = 0
        for client in clients:
            if self._send_raw(client, obj):
                delivered += 1
        return delivered