# External Imports
from celery import shared_task


@shared_task(bind=True, ignore_result=True)
def send_email_change_confirmation(self, activity_id: int, user_id: int, new_email: str,
                                   session_version: int, old_email: str) -> str:
    """The second half of an email-change request (auth.account_request_email_change queues one
    of these for EVERY request): decide whether the address is free and, if it is, send the
    confirmation link. It runs here, not in the web request, so the request does exactly the same
    work, and takes the same time, whether or not the address already has an account.

    `session_version` and `old_email` are the account's as they were WHEN THE REQUEST WAS MADE:
    the link is only sent if they still hold (see deliver_email_change_confirmation)."""
    from data_viz.auth.auth import deliver_email_change_confirmation   # lazy: auth imports this module
    return deliver_email_change_confirmation(activity_id, user_id, new_email, session_version, old_email)
