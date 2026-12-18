"""
notify.py — insert rows into the notifications table.

Called inside the same transaction as the corresponding action so the
notification and the audit line move together.
"""
from config import utc_now_iso


def notify(conn, *, recipient_username=None, recipient_role=None,
           actor_username=None, actor_role=None,
           kind, case_id=None, account_id=None, message):
    conn.execute(
        "INSERT INTO notifications "
        "(created_at, recipient_username, recipient_role, actor_username, "
        " actor_role, kind, case_id, account_id, message) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (utc_now_iso(), recipient_username, recipient_role,
         actor_username, actor_role, kind, case_id,
         account_id, message),
    )


def notify_role(conn, role, **kwargs):
    """Convenience: fan out to every user with the given role."""
    notify(conn, recipient_role=role, **kwargs)
