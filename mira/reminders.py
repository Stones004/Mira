"""Reminder rows and the loop that fires them. No model involved."""
import logging
import threading
from datetime import timedelta

from .clock import from_db, to_db

log = logging.getLogger("mira")
LATE_AFTER = timedelta(minutes=2)


class Reminders:
    def __init__(self, db, clock):
        self.db, self.clock = db, clock

    def get(self, rid):
        return self.db.one("SELECT * FROM reminders WHERE id=?", (rid,))

    def due(self, row):
        return from_db(row["due_at"], self.clock.tz)

    def add(self, text, when, link=""):
        with self.db.tx() as c:
            return c.execute(
                "INSERT INTO reminders (text, due_at, created_at, link) VALUES (?,?,?,?)",
                (text, to_db(when), to_db(self.clock.now()), link)).lastrowid

    def move(self, rid, when, snoozed=False):
        with self.db.tx() as c:
            c.execute("""UPDATE reminders SET due_at=?, status='pending', fired_at=NULL,
                         nag_count=0, snooze_count=snooze_count+? WHERE id=?""",
                      (to_db(when), int(snoozed), rid))

    def set_status(self, rid, status):
        with self.db.tx() as c:
            c.execute("UPDATE reminders SET status=? WHERE id=?", (status, rid))

    def upcoming(self, limit=20):
        return self.db.all("SELECT * FROM reminders WHERE status='pending' "
                           "ORDER BY due_at, id LIMIT ?", (limit,))

    def open(self):
        """Fired but not marked done, then upcoming."""
        return self.db.all("SELECT * FROM reminders WHERE status IN ('fired','pending') "
                           "ORDER BY status, due_at, id")

    def recently_fired(self, minutes):
        since = to_db(self.clock.now() - timedelta(minutes=minutes))
        return self.db.all("SELECT * FROM reminders WHERE status='fired' AND fired_at>=? "
                           "ORDER BY fired_at DESC, id DESC", (since,))


class Firing:
    """Calls notify(row, late) for everything due.

    The reminders table is the only record of what is due, so anything missed while
    the app was closed fires on the next start. A row is marked fired only after
    notify succeeds: a failed send is retried on the next check, never lost.
    """

    def __init__(self, reminders, notify, nag_minutes=0, nag_max=3):
        self.r, self.notify = reminders, notify
        self.nag_minutes, self.nag_max = nag_minutes, nag_max

    def tick(self):
        now = self.r.clock.now()
        rows = self.r.db.all("SELECT * FROM reminders WHERE status='pending' AND due_at<=? "
                             "ORDER BY due_at, id", (to_db(now),))
        if self.nag_minutes:
            since = to_db(now - timedelta(minutes=self.nag_minutes))
            rows += self.r.db.all("SELECT * FROM reminders WHERE status='fired' "
                                  "AND fired_at<=? AND nag_count<?", (since, self.nag_max))
        for row in rows:
            nag = row["status"] == "fired"
            try:
                self.notify(row, not nag and now - self.r.due(row) > LATE_AFTER)
            except Exception as e:
                log.warning("Could not deliver a reminder, will retry: %s", e)
                continue
            with self.r.db.tx() as c:
                # Conditions guard against a change made while notify was running.
                c.execute("""UPDATE reminders SET status='fired', fired_at=?, nag_count=nag_count+?
                             WHERE id=? AND status=? AND due_at=?""",
                          (to_db(now), int(nag), row["id"], row["status"], row["due_at"]))


class Ticker(threading.Thread):
    """A plain thread: all it has to do is look at the table every few seconds."""

    def __init__(self, firing, seconds):
        super().__init__(daemon=True, name="mira-reminders")
        self.firing, self.seconds, self.stop = firing, seconds, threading.Event()

    def run(self):
        while not self.stop.wait(self.seconds):
            try:
                self.firing.tick()
            except Exception:
                log.exception("Reminder check failed, will retry")
        self.firing.r.db.close()

    def shutdown(self, wait=True):
        self.stop.set()
        if wait:
            self.join(timeout=30)


def start_scheduler(firing, seconds):
    t = Ticker(firing, seconds)
    firing.tick()  # overdue ones go out straight away
    t.start()
    return t
