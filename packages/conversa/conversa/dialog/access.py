"""
Guest access to a conversation: a random token, not the row id.

WHY THIS EXISTS

The guest widget has no account, so for a long time "you may read this
transcript" meant "you know its id". Conversation ids are a SERIAL, so
knowing one is not a secret: counting 1, 2, 3 ... read every transcript
on the server, names and phone numbers from booking inquiries included.

So a conversation started from a public channel is issued a token: 32
random bytes, handed to the guest once, in the response to the turn that
created it. Reading, continuing or escalating the conversation from that
channel requires it.

ONLY THE HASH IS STORED. A token is a bearer credential; a copy of the
database should not be a copy of every guest's key. SHA-256 rather than
bcrypt is deliberate: the input is 256 bits of randomness, not a password,
so there is nothing for a slow hash to protect against, and this check
runs on every widget poll.

A NULL hash means no public capability was ever issued (a conversation
from before this existed, or from a channel that identifies the guest
another way, such as WhatsApp's phone number). Such a conversation is
unreachable by token, which is the safe reading.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

#: Header the guest widget sends the token in. A header rather than a
#: query parameter so it does not end up in access logs or a Referer.
TOKEN_HEADER = "X-Conversation-Token"


def new_token() -> tuple[str, str]:
    """A fresh (token, hash) pair. Give the token to the guest, store the hash."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(supplied: str | None, stored_hash: str | None) -> bool:
    """Constant-time check. False for a missing token or a missing hash."""
    if not supplied or not stored_hash:
        return False
    return hmac.compare_digest(hash_token(supplied.strip()), stored_hash)
