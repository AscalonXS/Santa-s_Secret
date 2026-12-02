import secrets

MIN_PLAYERS = 3
PAIR_KEY_BYTES = 8

_rng = secrets.SystemRandom()


def new_pair_key() -> str:
    return "P:" + secrets.token_hex(PAIR_KEY_BYTES)


def make_assignments(user_ids: list[int]) -> list[tuple[int, int, str]]:
    if len(user_ids) < MIN_PLAYERS or len(set(user_ids)) != len(user_ids):
        raise ValueError("need at least 3 distinct players")
    order = list(user_ids)
    _rng.shuffle(order)
    return [(santa, order[(i + 1) % len(order)], new_pair_key())
            for i, santa in enumerate(order)]
