def run_on_commit(testcase, client):
    """Make every ``client.post`` run its on-commit callbacks, as a real request does.

    A view emits its Domain event inside the request's transaction, and the notification handler runs from
    the event's on-commit dispatch, which ``TestCase`` otherwise never fires.
    """

    post = client.post

    def post_and_commit(*args, **kwargs):
        with testcase.captureOnCommitCallbacks(execute=True):
            return post(*args, **kwargs)

    client.post = post_and_commit
    return client


def create_media(owner, title="Test", friendly_token="tok1", state="public"):  # noqa: S107
    from files.models import Media
    from files.tests.helpers import create_test_media

    media = create_test_media(owner, friendly_token=friendly_token, state=state)
    Media.objects.filter(pk=media.pk).update(title=title)
    media.refresh_from_db()
    return media
