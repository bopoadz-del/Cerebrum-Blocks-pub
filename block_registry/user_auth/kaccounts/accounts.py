"""People, their passwords, sessions and tokens."""

from __future__ import annotations

import os
import secrets
import time
import unicodedata
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from sqlalchemy import Engine, Select, delete, func, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from . import errors as say
from . import secrets_and_codes as codes
from .errors import Refused
from .tables import (
    LINKS,
    PEOPLE,
    REFRESH,
    SESSIONS,
    TRIES,
    connected,
    make_tables,
    open_engine,
)

SECRET_SETTING = "AUTH_SECRET"
FREE_TRIES = 5
FIRST_WAIT_S, LONGEST_WAIT_S = 30, 900
FORGET_TRIES_S = 86_400
RESET, CONFIRM = "reset", "confirm"
_SAME_WORDS = "the email or the password is wrong"
_ANYBODY: Any = object()  # no role was asked for, which is not the same as a role that is missing


class Accounts:
    """The people of one ``customer`` of the product, or of the whole product when none is named.

    ``database`` is a SQLite file or a PostgreSQL address (else ``DATABASE_URL``), or give the product's own ``engine``.
    ``secret`` signs the access tokens (else ``AUTH_SECRET``): 32 characters or more, made at random, the same after a
    restart. There is no default. ``roles`` are the product's own words, the first one for a new person.

    When ``secret`` is changed, every access token ends at once; sessions go on with their refresh tokens until
    ``end_all_sessions``. The secrets of the authenticator apps are saved encrypted with a key made from it, so they can
    no longer be read: whoever has codes on is refused with "totp must be set up again" until ``clear_totp``.

    With ``engine``, a call here is a transaction of its own, also inside one of the product's: in SQLite it is refused
    there, in PostgreSQL it is saved whether or not the product's own one is. ``TryAgain`` says that another change was
    in the way for 30 seconds: nothing was saved, and the call is made again.

    A method that takes ``access_token`` acts for the person who holds it. One that takes ``user`` (an id or an email)
    acts for the product's own server or its admin: check with ``who(token, role=...)`` first, who is asking.
    """

    def __init__(
        self, database: str | os.PathLike[str] | None = None, secret: str | None = None, *, engine: Engine | None = None,
        customer: str = "", roles: Sequence[str] = ("user", "admin"), confirm_first: bool = False, access_ttl_s: int = 900,
        refresh_ttl_s: int = 604_800, link_ttl_s: int = 3_600, clock: Callable[[], float] = time.time,
    ) -> None:
        self._secret = _signing_secret(secret)
        self._codes_key = codes.key_for_codes(self._secret)
        if engine is not None and (not isinstance(engine, Engine) or database is not None):
            raise Refused(say.BAD_INPUT, "give an SQLAlchemy engine or a database setting, one of the two")
        if not isinstance(customer, str) or len(customer) > 255 or not customer.isprintable() or (customer and not customer.strip()):
            raise Refused(say.BAD_INPUT, "customer must be text, 255 characters at most")
        if not isinstance(roles, (list, tuple)) or not roles or any(not isinstance(r, str) or not r.strip() or not r.isprintable() or len(r) > 64 for r in roles):
            raise Refused(say.BAD_INPUT, "roles must be a list of one word or more")
        for what, seconds, most in (("access_ttl_s", access_ttl_s, 86_400), ("refresh_ttl_s", refresh_ttl_s, 366 * 86_400),
                                    ("link_ttl_s", link_ttl_s, 7 * 86_400)):
            if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= most:
                raise Refused(say.BAD_INPUT, f"{what} must be a whole number of seconds from 1 to {most}")
        self.customer, self.roles, self.confirm_first = customer, tuple(roles), bool(confirm_first)
        self.access_ttl_s, self.refresh_ttl_s, self.link_ttl_s = access_ttl_s, refresh_ttl_s, link_ttl_s
        self._clock = clock
        self._own = engine is None
        self.engine = open_engine(database) if engine is None else engine
        make_tables(self.engine)

    def close(self) -> None:
        """Give back the connections it opened itself."""
        if self._own:
            self.engine.dispose()

    def _now(self) -> int:
        return int(self._clock())

    # ---------- people ----------
    def register(self, email: str, password: str, name: str = "", role: str | None = None) -> dict[str, Any]:
        """Add a person and give what is known of them, never the password or its hash."""
        email = _email(email)
        form = codes.usable_password(password, email)
        if not isinstance(name, str) or len(name) > 255 or not name.isprintable():
            raise Refused(say.BAD_INPUT, "the name must be text, 255 characters at most")
        row = {
            "id": uuid.uuid4().hex, "customer": self.customer, "email": email, "name": name.strip(), "role": self._role(role),
            "password_hash": codes.make_hash(form), "made_at": self._now(), "confirmed": False, "blocked": False,
            "totp_secret": None, "totp_waiting": None, "totp_step": 0,
        }
        try:
            with connected(self.engine, writing=True) as c:
                if c.execute(self._with_email(email)).first() is not None:
                    raise Refused(say.TAKEN, "this email has an account already")
                c.execute(PEOPLE.insert().values(row))
        except IntegrityError:
            raise Refused(say.TAKEN, "this email has an account already") from None
        return self.person(row["id"])

    def person(self, user: str) -> dict[str, Any]:
        """What is known of a person, by id or email."""
        with connected(self.engine) as c:
            return _public(self._find(c, user))

    def people(self, limit: int | None = None, offset: int = 0) -> list[dict[str, Any]]:
        """The people by email: all of them, or ``limit`` of them after the first ``offset``."""
        for what, value, low in (("limit", limit, 1), ("offset", offset, 0)):
            if not (what == "limit" and value is None) and (isinstance(value, bool) or not isinstance(value, int) or not low <= value < 2**31):
                raise Refused(say.BAD_INPUT, f"{what} must be a whole number, {low} or more")
        asked = select(PEOPLE).where(PEOPLE.c.customer == self.customer).order_by(PEOPLE.c.email, PEOPLE.c.id)
        if limit is not None or offset:
            asked = asked.limit(2**31 if limit is None else limit).offset(offset)
        with connected(self.engine) as c:
            return [_public(row) for row in c.execute(asked)]

    def page_of_people(self, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        """``limit`` of the people, how many there are (``total``), and where the next page starts: ``next_offset``, None after the last."""
        people = self.people(limit, offset)
        with connected(self.engine) as c:
            total = c.execute(select(func.count()).select_from(PEOPLE).where(PEOPLE.c.customer == self.customer)).scalar_one()
        seen = offset + len(people)
        return {"people": people, "count": len(people), "total": total, "next_offset": seen if people and seen < total else None}

    def set_role(self, user: str, role: str) -> dict[str, Any]:
        """Give a person another of the product's roles. It holds from their next call."""
        if role is None:
            raise Refused(say.BAD_INPUT, "which role is missing")
        return self._change(user, role=self._role(role))

    def block(self, user: str) -> dict[str, Any]:
        """Close an account: every session ends now, and no sign-in is taken until ``unblock``."""
        with connected(self.engine, writing=True) as c:
            row = self._find(c, user, hold=True)
            c.execute(update(PEOPLE).where(PEOPLE.c.id == row.id).values(blocked=True))
            c.execute(delete(LINKS).where(LINKS.c.person == row.id))
            _end(c, SESSIONS.c.person == row.id, "account blocked")
        return self.person(row.id)

    def unblock(self, user: str) -> dict[str, Any]:
        """Open the account again. The person signs in anew."""
        return self._change(user, blocked=False)

    def _change(self, user: str, **values: Any) -> dict[str, Any]:
        with connected(self.engine, writing=True) as c:
            row = self._find(c, user, hold=True)
            c.execute(update(PEOPLE).where(PEOPLE.c.id == row.id).values(values))
        return self.person(row.id)

    def _role(self, role: Any) -> str:
        if role is None:
            return self.roles[0]
        if not isinstance(role, str) or role not in self.roles:
            raise Refused(say.BAD_INPUT, f"{role!r} is not a role here: use one of {', '.join(self.roles)}")
        return role

    def _with_email(self, email: str) -> Select[Any]:
        """The account of an address. One saved before addresses were brought to one form (see ``_email``) is found as well."""
        saved_as = {email, unicodedata.normalize("NFD", email)}
        return select(PEOPLE).where(PEOPLE.c.customer == self.customer, PEOPLE.c.email.in_(sorted(saved_as))).order_by(PEOPLE.c.email != email).limit(1)

    def _find(self, c: Connection, user: Any, hold: bool = False) -> Any:
        """The person's row. A change holds it first (``hold``), before anything else of that person: so changes to one
        person come one after the other, each seeing what the last one left, and never wait for each other in a ring."""
        if not isinstance(user, str) or not user.strip():
            raise Refused(say.BAD_INPUT, "which person is missing: give an id or an email, as text")
        asked = self._with_email(_email(user)) if "@" in user else select(PEOPLE).where(
            PEOPLE.c.customer == self.customer, PEOPLE.c.id == _plain(user, "the person's id"))
        row = c.execute(asked.with_for_update(key_share=True) if hold else asked).first()
        if row is None:
            raise Refused(say.UNKNOWN, "there is no such person here")
        return row

    # ---------- signing in ----------
    def sign_in(self, email: str, password: str, code: str | None = None, device: str = "") -> dict[str, Any]:
        """Start a session: a short access token for each call, and a refresh token to get the next pair.

        An unknown email and a wrong password get the same words after the same work. After five wrong tries in a row the
        next is taken only after a wait, longer each time (``wait_s``), whether or not the email has an account.
        """
        email = _email(email)
        if not isinstance(password, str) or not password.strip():
            raise Refused(say.BAD_INPUT, "a password is required")
        if not isinstance(device, str):
            raise Refused(say.BAD_INPUT, "device must be text")
        with connected(self.engine) as c:
            row = c.execute(self._with_email(email)).first()
        self._prove(email, row, password, code)
        if row.blocked:
            raise Refused(say.BLOCKED, "this account is blocked")
        if self.confirm_first and not row.confirmed:
            raise Refused(say.NOT_CONFIRMED, "the email is not confirmed yet: open the link that was sent to it")
        now, session = self._now(), uuid.uuid4().hex
        device = "".join(ch for ch in device if ch.isprintable())[:255]
        with connected(self.engine, writing=True) as c:
            same = self._find(c, row.id, hold=True)
            if same.blocked or same.password_hash != row.password_hash:
                raise Refused(say.WRONG, _SAME_WORDS)  # it changed while the password was being checked
            self._clear_out(c, row.id, now)
            c.execute(SESSIONS.insert().values(id=session, person=row.id, device=device, made_at=now, used_at=now,
                                               ends_at=now + self.refresh_ttl_s, ended=None))
            return self._pair(c, row.id, session, now)

    def refresh(self, refresh_token: str) -> dict[str, Any]:
        """The next pair of tokens. A refresh token works once; one that comes a second time was copied, and ends the session."""
        key, now = _digest(refresh_token, say.BAD_REFRESH), self._now()
        with connected(self.engine, writing=True) as c:
            mine = REFRESH.c.digest == key
            found = self._session_of(c, mine)
            if found is not None:
                self._find(c, found.person, hold=True)
            took = c.execute(update(REFRESH).where(mine, REFRESH.c.used.is_(False), REFRESH.c.ends_at > now).values(used=True)).rowcount
            found = self._session_of(c, mine)  # again: as it is now that nobody else changes it
            if found is None or found.ended or found.blocked or found.ends_at <= now:
                raise Refused(say.BAD_REFRESH, "this session is over: sign in again")
            if took:
                return self._pair(c, found.person, found.id, now)
            _end(c, SESSIONS.c.id == found.id, "a used refresh token came again")
        raise Refused(say.BAD_REFRESH, "this refresh token was used before, so the session was ended: sign in again")

    def who(self, access_token: str, role: str = _ANYBODY) -> dict[str, Any]:
        """The person who holds this access token, and their ``session``. With ``role``, only a person who has it.

        It looks in the database, so a session that ended or an account that was blocked is refused at once.
        """
        if role is None:
            raise Refused(say.BAD_INPUT, "role is given and empty: say which, or leave it out for anybody who is signed in")
        if role is not _ANYBODY:
            self._role(role)
        now = self._now()
        claims = codes.decode_access(access_token, self._secret, now)
        if claims is None or claims.get("type") != "access" or not isinstance(claims.get("sid"), str):
            raise Refused(say.NOT_SIGNED_IN, "the access token is missing, wrong or has ended")
        asked = select(PEOPLE, SESSIONS.c.ended, SESSIONS.c.ends_at).join(SESSIONS, SESSIONS.c.person == PEOPLE.c.id).where(
            SESSIONS.c.id == claims["sid"], PEOPLE.c.id == claims.get("sub"), PEOPLE.c.customer == self.customer)
        with connected(self.engine) as c:
            found = c.execute(asked).first()
        if found is None or found.ended or found.blocked or found.ends_at <= now:
            raise Refused(say.NOT_SIGNED_IN, "this session is over: sign in again")
        if role is not _ANYBODY and found.role != role:
            raise Refused(say.NOT_ALLOWED, f"this needs the role {role!r}")
        return {**_public(found), "session": claims["sid"]}

    def sign_out(self, access_token: str | None = None, refresh_token: str | None = None) -> dict[str, Any]:
        """End the session of either token. The refresh token will do when the access token has run out."""
        if refresh_token is None:
            session = self.who(access_token)["session"]
        else:
            with connected(self.engine) as c:
                found = self._session_of(c, REFRESH.c.digest == _digest(refresh_token, say.NOT_SIGNED_IN))
            session = found.id if found is not None else ""
        with connected(self.engine, writing=True) as c:
            ended = _end(c, SESSIONS.c.id == session, "signed out")
        if not ended:
            raise Refused(say.NOT_SIGNED_IN, "there is no such session, or it is over")
        return {"ended": ended}

    def sessions(self, access_token: str) -> list[dict[str, Any]]:
        """The person's open sessions, the latest used first; ``this`` marks the one that asks."""
        me = self.who(access_token)
        asked = select(SESSIONS).where(SESSIONS.c.person == me["id"], SESSIONS.c.ended.is_(None), SESSIONS.c.ends_at > self._now())
        with connected(self.engine) as c:
            rows = c.execute(asked.order_by(SESSIONS.c.used_at.desc(), SESSIONS.c.id)).all()
        return [{"session": r.id, "device": r.device, "made_at": _time(r.made_at), "used_at": _time(r.used_at), "this": r.id == me["session"]}
                for r in rows]

    def end_session(self, access_token: str, session: str) -> dict[str, Any]:
        """End one of the person's own sessions, such as the one on a lost phone."""
        me = self.who(access_token)
        if not isinstance(session, str) or not session.strip():
            raise Refused(say.BAD_INPUT, "which session is missing")
        session = _plain(session, "the session")
        with connected(self.engine, writing=True) as c:
            ended = _end(c, (SESSIONS.c.id == session) & (SESSIONS.c.person == me["id"]), "ended by the person")
        if not ended:
            raise Refused(say.UNKNOWN_SESSION, "you have no such open session")
        return {"ended": ended}

    def end_all_sessions(self, user: str) -> dict[str, Any]:
        """End every session of a person; for "sign out everywhere", ``end_all_sessions(who(token)["id"])``."""
        with connected(self.engine, writing=True) as c:
            return {"ended": _end(c, SESSIONS.c.person == self._find(c, user, hold=True).id, "all sessions ended")}

    def _session_of(self, c: Connection, which: Any) -> Any:
        """The session of a refresh token, when it is one of this customer's."""
        joined = REFRESH.join(SESSIONS, SESSIONS.c.id == REFRESH.c.session).join(PEOPLE, PEOPLE.c.id == SESSIONS.c.person)
        asked = select(SESSIONS.c.id, SESSIONS.c.person, SESSIONS.c.ended, REFRESH.c.ends_at, PEOPLE.c.blocked).select_from(joined)
        return c.execute(asked.where(which, PEOPLE.c.customer == self.customer)).first()

    def _pair(self, c: Connection, person: str, session: str, now: int) -> dict[str, Any]:
        refresh_token, ends_at = secrets.token_urlsafe(32), now + self.refresh_ttl_s
        c.execute(REFRESH.insert().values(digest=codes.digest(refresh_token), session=session, ends_at=ends_at, used=False))
        c.execute(update(SESSIONS).where(SESSIONS.c.id == session).values(used_at=now, ends_at=ends_at))
        access_token = codes.sign_access({"sub": person, "sid": session, "type": "access"}, self._secret, self.access_ttl_s, now)
        return {"access_token": access_token, "refresh_token": refresh_token, "token_type": "bearer", "expires_in": self.access_ttl_s,
                "session": session}

    def _clear_out(self, c: Connection, person: str, now: int) -> None:
        old = (SESSIONS.c.person == person) & (SESSIONS.c.ends_at <= now)
        c.execute(delete(REFRESH).where(REFRESH.c.session.in_(select(SESSIONS.c.id).where(old))))
        c.execute(delete(SESSIONS).where(old))
        _sweep(c, LINKS.c.digest, LINKS.c.ends_at <= now)

    # ---------- proving who one is, slowly after wrong tries ----------
    def _prove(self, email: str, row: Any, password: str, code: Any, with_code: bool = True) -> None:
        """The right password, and the right code when the person has codes on. Anything else counts as a wrong try.

        The slow work is done first, side by side. Then the tries for one email are judged one after the other, and one
        that comes after the last free wrong try is told to wait and nothing more, right or wrong. So many guesses at
        once are no way round the wait, and right passwords at the same moment are all let in.
        """
        who, now = codes.digest(f"{self.customer}\n{email}"), self._now()
        with connected(self.engine) as c:
            wait_until = c.execute(select(TRIES.c.wait_until).where(TRIES.c.who == who)).scalar()
        if wait_until is not None and wait_until > now:
            raise _wait(wait_until - now)
        right = codes.right_password(password, None if row is None else row.password_hash)
        with connected(self.engine, writing=True) as c:
            refusal = self._judge(c, who, row, right, code, with_code)
        if refusal is not None:  # only now, for the wrong try must be saved
            raise refusal

    def _judge(self, c: Connection, who: str, row: Any, right: bool, code: Any, with_code: bool) -> Refused | None:
        now, mine = self._now(), TRIES.c.who == who
        person = None if row is None else self._find(c, row.id, hold=True)  # the person first, then the tries, as everywhere
        _sweep(c, TRIES.c.who, TRIES.c.last_at < now - FORGET_TRIES_S)
        made = (postgresql if c.dialect.name == "postgresql" else sqlite).insert(TRIES).values(who=who, wrong=0, last_at=now, wait_until=0)
        c.execute(made.on_conflict_do_update(index_elements=[TRIES.c.who], set_={"who": who}))  # new or not, it is held now
        tries = c.execute(select(TRIES).where(mine)).one()
        if tries.wait_until > now:
            return _wait(tries.wait_until - now)
        if person is not None and person.password_hash != row.password_hash:
            return Refused(say.WRONG, _SAME_WORDS)  # it changed while the password was being checked
        refusal = None if right else Refused(say.WRONG, _SAME_WORDS)
        if right and with_code and person.totp_secret:
            if code is None or code == "":  # the password was right: not a wrong try
                return Refused(say.CODE_NEEDED, "the six digits of the authenticator app are needed too")
            secret = codes.unlocked(person.totp_secret, self._codes_key, person.id)
            if secret is None:
                return Refused(say.CODE_LOST, "the authenticator app cannot be checked, for the signing secret was changed since it was "
                                              "set up: an admin clears it, and it is set up again")
            step = codes.totp_step(secret, code, now)
            if step is None or step <= person.totp_step:
                refusal = Refused(say.CODE_NEEDED, "the code is wrong or was used already: take the next one")
            else:
                c.execute(update(PEOPLE).where(PEOPLE.c.id == person.id).values(totp_step=step))
        if refusal is None:
            c.execute(delete(TRIES).where(mine))
            return None
        wrong = tries.wrong + 1
        wait = min(FIRST_WAIT_S * 2 ** min(wrong - FREE_TRIES, 10), LONGEST_WAIT_S) if wrong >= FREE_TRIES else 0
        c.execute(update(TRIES).where(mine).values(wrong=wrong, last_at=now, wait_until=now + wait if wait else 0))
        return refusal

    # ---------- a new password ----------
    def change_password(self, access_token: str, old_password: str, new_password: str) -> dict[str, Any]:
        """The person changes their own password. Their other sessions end; this one stays."""
        me = self.who(access_token)
        form = codes.usable_password(new_password, me["email"])
        if not isinstance(old_password, str) or not old_password.strip():
            raise Refused(say.BAD_INPUT, "the old password is required")
        if codes.same_form(old_password) == form:
            raise Refused(say.BAD_INPUT, "the new password is the old one")
        with connected(self.engine) as c:
            row = self._find(c, me["id"])
        self._prove(row.email, row, old_password, None, with_code=False)  # a code was given at this session's sign-in
        new = codes.make_hash(form)
        with connected(self.engine, writing=True) as c:
            unchanged = (PEOPLE.c.id == row.id) & (PEOPLE.c.password_hash == row.password_hash)
            if not c.execute(update(PEOPLE).where(unchanged).values(password_hash=new)).rowcount:
                raise Refused(say.WRONG, "the password was changed a moment ago: sign in again")
            c.execute(delete(LINKS).where(LINKS.c.person == row.id, LINKS.c.purpose == RESET))
            others = (SESSIONS.c.person == row.id) & (SESSIONS.c.id != me["session"])
            return {"changed": True, "ended": _end(c, others, "password changed")}

    def start_reset(self, email: str) -> dict[str, Any]:
        """A one-time token for a "forgot password" link; the product sends it to that email itself.

        ``token`` is None when no open account has the email. Tell the asker the same words either way.
        """
        return self._link(email, RESET)

    def finish_reset(self, token: str, new_password: str) -> dict[str, Any]:
        """Set a new password from the link. It works once, and ends every session."""
        with connected(self.engine) as c:
            row = self._by_link(c, token, RESET)
        new = codes.make_hash(codes.usable_password(new_password, row.email))
        with connected(self.engine, writing=True) as c:
            self._find(c, row.id, hold=True)
            self._use_link(c, token, RESET)
            # the link went to the person's own mailbox, so the email is proved with it
            c.execute(update(PEOPLE).where(PEOPLE.c.id == row.id).values(password_hash=new, confirmed=True))
            c.execute(delete(LINKS).where(LINKS.c.person == row.id))
            c.execute(delete(TRIES).where(TRIES.c.who == codes.digest(f"{self.customer}\n{row.email}")))
            return {"changed": True, "ended": _end(c, SESSIONS.c.person == row.id, "password reset")}

    def start_confirm(self, email: str) -> dict[str, Any]:
        """A one-time token for a "confirm your email" link, as ``start_reset`` gives one. None when it is confirmed."""
        return self._link(email, CONFIRM)

    def confirm_email(self, token: str) -> dict[str, Any]:
        """The email is the person's own: they opened the link that was sent to it."""
        with connected(self.engine, writing=True) as c:
            row = self._by_link(c, token, CONFIRM)
            self._find(c, row.id, hold=True)
            self._use_link(c, token, CONFIRM)
            c.execute(update(PEOPLE).where(PEOPLE.c.id == row.id).values(confirmed=True))
        return self.person(row.id)

    def _link(self, email: Any, purpose: str) -> dict[str, Any]:
        email = _email(email)
        with connected(self.engine, writing=True) as c:
            row = c.execute(self._with_email(email).with_for_update(key_share=True)).first()  # of two at once the second takes the first one's link away
            if row is None or row.blocked or (purpose == CONFIRM and row.confirmed):
                return {"email": email, "token": None}
            token = secrets.token_urlsafe(32)
            c.execute(delete(LINKS).where(LINKS.c.person == row.id, LINKS.c.purpose == purpose))  # the newest link only
            c.execute(LINKS.insert().values(digest=codes.digest(token), person=row.id, purpose=purpose, ends_at=self._now() + self.link_ttl_s))
        return {"email": email, "token": token, "ends_in": self.link_ttl_s}

    def _by_link(self, c: Connection, token: Any, purpose: str) -> Any:
        asked = select(PEOPLE).join(LINKS, LINKS.c.person == PEOPLE.c.id).where(
            LINKS.c.digest == _digest(token, say.BAD_LINK), LINKS.c.purpose == purpose, LINKS.c.ends_at > self._now(),
            PEOPLE.c.customer == self.customer, PEOPLE.c.blocked.is_(False))
        row = c.execute(asked).first()
        if row is None:
            raise Refused(say.BAD_LINK, "this link was used, has ended or is not one of ours: ask for a new one")
        return row

    def _use_link(self, c: Connection, token: str, purpose: str) -> None:
        if not c.execute(delete(LINKS).where(LINKS.c.digest == codes.digest(token), LINKS.c.purpose == purpose)).rowcount:
            raise Refused(say.BAD_LINK, "this link was used a moment ago")

    # ---------- six digits from an authenticator app ----------
    def start_totp(self, user: str, issuer: str = "") -> dict[str, Any]:
        """A new secret for the person's authenticator app, as text and as the ``uri`` a QR code holds.

        Nothing changes at sign-in until ``confirm_totp`` has seen a right code.
        """
        if not isinstance(issuer, str) or ":" in issuer or not issuer.isprintable() or len(issuer) > 255:
            raise Refused(say.BAD_INPUT, "issuer must be the product's name, without a colon, 255 characters at most")
        secret, issuer = codes.new_totp_secret(), issuer.strip()
        with connected(self.engine, writing=True) as c:
            row = self._find(c, user, hold=True)
            if row.totp_secret:
                raise Refused(say.NOT_ALLOWED, "codes are on for this person: turn them off first")
            c.execute(update(PEOPLE).where(PEOPLE.c.id == row.id).values(totp_waiting=codes.locked_up(secret, self._codes_key, row.id)))
        label = quote(f"{issuer}:{row.email}" if issuer else row.email, safe="@:")
        return {"secret": secret, "uri": f"otpauth://totp/{label}?secret={secret}" + (f"&issuer={quote(issuer)}" if issuer else "")}

    def confirm_totp(self, user: str, code: str) -> dict[str, Any]:
        """Turn codes on, once the app shows a right one. From then on each sign-in needs a code, and each code works
        once: the one given here is used up too, so the first sign-in takes the next."""
        with connected(self.engine, writing=True) as c:
            row = self._find(c, user, hold=True)
            if not row.totp_waiting:
                raise Refused(say.NOT_STARTED, "no authenticator app is being set up for this person")
            secret = codes.unlocked(row.totp_waiting, self._codes_key, row.id)
            if secret is None:
                raise Refused(say.CODE_LOST, "the signing secret was changed since this set-up began: begin it again")
            step = codes.totp_step(secret, code, self._now())
            if step is None:
                raise Refused(say.BAD_CODE, "the code is wrong: check the phone's clock and take the next one")
            c.execute(update(PEOPLE).where(PEOPLE.c.id == row.id).values(totp_secret=row.totp_waiting, totp_waiting=None, totp_step=step))
        return {"totp_enabled": True}

    def stop_totp(self, user: str, password: str, code: str) -> dict[str, Any]:
        """Turn codes off for a person who gives the password and a right code."""
        if not isinstance(password, str) or not password.strip():
            raise Refused(say.BAD_INPUT, "a password is required")
        with connected(self.engine) as c:
            row = self._find(c, user)
        if not row.totp_secret:
            raise Refused(say.NOT_STARTED, "codes are not on for this person")
        self._prove(row.email, row, password, code)
        return self.clear_totp(row.id)

    def clear_totp(self, user: str) -> dict[str, Any]:
        """For an admin, when the phone is lost or the signing secret was changed: codes off, without one."""
        self._change(user, totp_secret=None, totp_waiting=None, totp_step=0)
        return {"totp_enabled": False}


def _signing_secret(secret: Any) -> str:
    if secret is None:
        secret = os.environ.get(SECRET_SETTING) or None
    if secret is None or (isinstance(secret, str) and not secret.strip()):
        raise Refused(say.BAD_INPUT, f"a signing secret is required: give one, or set {SECRET_SETTING}. There is no default")
    if isinstance(secret, str) and any("\ud800" <= ch <= "\udfff" for ch in secret):
        raise Refused(say.BAD_INPUT, "the signing secret holds a character that is not text")
    if not isinstance(secret, str) or len(secret.encode("utf-8")) < codes.SHORTEST_SECRET or len(set(secret)) < 8:
        raise Refused(say.BAD_INPUT, f"the signing secret is too easy to guess: make {codes.SHORTEST_SECRET} characters or more at random")
    return secret


def _email(email: Any) -> str:
    """The address in one form: small letters, and an accented letter as one character (NFC), however it was typed."""
    if not isinstance(email, str) or not email.strip():
        raise Refused(say.BAD_INPUT, "an email is required")
    email = unicodedata.normalize("NFC", unicodedata.normalize("NFC", email).strip().lower())
    before, _, after = email.partition("@")
    if not before or not after or "@" in after or " " in email or len(email) > 254 or not email.isprintable():
        raise Refused(say.BAD_INPUT, "this is not an email address")
    return email


def _wait(left: int) -> Refused:
    return Refused(say.WAIT, f"too many wrong tries: try again in {left} seconds", wait_s=left)


def _plain(value: str, what: str) -> str:
    """Text the database can be asked for: half an emoji or a zero byte would end in an error of the driver's."""
    if not value.strip().isprintable():
        raise Refused(say.BAD_INPUT, f"{what} holds a character that is not text")
    return value.strip()


def _digest(token: Any, code: str) -> str:
    if not isinstance(token, str) or not token.strip():
        raise Refused(code, "the token is missing")
    return codes.digest(token)


def _sweep(c: Connection, key: Any, old: Any) -> None:
    """Clear away what has run out, of anybody. What another change holds at this moment is left for the next time."""
    c.execute(delete(key.table).where(key.in_(select(key).where(old).with_for_update(skip_locked=True))))


def _end(c: Connection, which: Any, why: str) -> int:
    return c.execute(update(SESSIONS).where(which, SESSIONS.c.ended.is_(None)).values(ended=why)).rowcount


def _time(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def _public(row: Any) -> dict[str, Any]:
    return {
        "id": row.id, "customer": row.customer, "email": row.email, "name": row.name, "role": row.role, "confirmed": bool(row.confirmed),
        "blocked": bool(row.blocked), "totp_enabled": bool(row.totp_secret), "made_at": _time(row.made_at),
    }
