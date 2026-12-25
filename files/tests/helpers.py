"""Shared test helpers for the files app."""

import json
import uuid
from typing import Any
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client

from files.models import Media

User = get_user_model()


def new_browser() -> Any:
    """A client with no cookies, standing in for another browser.

    Typed Any because the checker infers a request, not a response, from Client.get().
    """
    return Client()


def create_test_user(**kwargs):
    """Create a user with a unique username to avoid conflicts in mirrored test DBs."""
    defaults = {
        "username": f"test_{uuid.uuid4().hex[:8]}",
        "password": "testpass1234567890",
    }
    defaults.update(kwargs)
    return User.objects.create_user(**defaults)


def ensure_media_insert_defaults():
    """Allow mirrored local test DBs to carry legacy non-model media columns."""
    model_columns = {field.column for field in Media._meta.fields}
    default_by_type = {
        "bool": "false",
        "int2": "0",
        "int4": "0",
        "int8": "0",
    }

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT column_name, udt_name
            FROM information_schema.columns
            WHERE table_name = 'files_media'
              AND is_nullable = 'NO'
              AND column_default IS NULL
            """
        )
        for column_name, udt_name in cursor.fetchall():
            if column_name in model_columns or udt_name not in default_by_type:
                continue
            cursor.execute(
                f"ALTER TABLE files_media ALTER COLUMN {connection.ops.quote_name(column_name)} "
                f"SET DEFAULT {default_by_type[udt_name]}"
            )


def create_test_media(user, **kwargs):
    """Create test media. State is set via update() to bypass save() override."""
    state = kwargs.pop("state", "public")
    ensure_media_insert_defaults()
    defaults = {
        "media_type": "video",
        "duration": 120,
        "views": 0,
        "likes": 0,
        "dislikes": 0,
        "reported_times": 0,
        "encoding_status": "success",
        "is_reviewed": True,
    }
    defaults.update(kwargs)
    with patch.object(Media, "media_init", return_value=None):
        media = Media.objects.create(title="Test", user=user, **defaults)
    # Set state after creation to avoid save() overriding it with get_default_state()
    Media.objects.filter(pk=media.pk).update(state=state)
    media.refresh_from_db()
    return media


def make_vite_loader_mock():
    """Return a mock DjangoViteAssetLoader that emits no-op asset tags."""
    mock_instance = MagicMock()
    mock_instance.generate_vite_asset.return_value = ""
    mock_instance.generate_vite_asset_url.return_value = "/static/fake.js"
    mock_instance.generate_vite_legacy_polyfills.return_value = ""
    mock_instance.generate_vite_react_hmr.return_value = ""
    return mock_instance


def extract_json_script_body(content, script_id):
    """Return a json_script body by id, or None when the script tag is absent."""
    start_marker = f'id="{script_id}" type="application/json">'
    end_marker = "</script>"
    start = content.find(start_marker)
    if start == -1:
        return None
    start += len(start_marker)
    end = content.find(end_marker, start)
    if end == -1:
        return None
    return content[start:end]


def extract_json_script_payload(content, script_id):
    """Parse a json_script payload by id, or None when the script tag is absent."""
    body = extract_json_script_body(content, script_id)
    if body is None:
        return None
    return json.loads(body)


def issue_client_token(client, media):
    """Issue a restricted-media token bound to the test client's session, as the password form would."""
    from files.token_utils import generate_token

    session = client.session
    session.save()
    return generate_token(media, session.session_key)


def issue_client_viewing_pass(client, media):
    """Issue a viewing pass bound to the test client's session, as the viewing-pass endpoint would."""
    from files.token_utils import generate_viewing_pass

    session = client.session
    session.save()
    return generate_viewing_pass(media, session.session_key).token
