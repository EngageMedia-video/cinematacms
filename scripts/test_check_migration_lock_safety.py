import tempfile
import textwrap
import unittest
from pathlib import Path

from scripts.check_migration_lock_safety import check

INITIAL = """
    migrations.CreateModel(
        name="Media",
        fields=[
            ("id", models.AutoField(primary_key=True)),
            ("title", models.CharField(max_length=100, help_text="Title")),
            ("views", models.IntegerField(default=0)),
            ("filename", models.CharField(max_length=200, db_index=True)),
            ("media_file", models.FileField(max_length=500)),
        ],
    ),
    migrations.CreateModel(
        name="Playlist",
        fields=[
            ("id", models.AutoField(primary_key=True)),
            ("title", models.CharField(max_length=90)),
        ],
    ),
"""

MEDIA_INDEX = """migrations.AddIndex(
    model_name="media",
    index=models.Index(fields=["title"], name="media_title_idx"),
),
"""


def migration(operations):
    body = textwrap.indent(textwrap.dedent(operations).strip("\n"), " " * 8)
    return (
        "import datetime\nimport uuid\n\n"
        "import django.utils.timezone\n"
        "from django.contrib.postgres.operations import AddIndexConcurrently\n"
        "from django.db import migrations, models\n\n\n"
        "class Migration(migrations.Migration):\n"
        "    dependencies = []\n\n"
        f"    operations = [\n{body}\n    ]\n"
    )


class LockSafetyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.write("files", "0001_initial.py", INITIAL)

    def write(self, app, name, operations):
        path = self.root / app / "migrations" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(migration(operations))

    def messages(self, cutoffs=None):
        return [
            f"{finding.path}:{finding.line}: {finding.message}" for finding in check(self.root, cutoffs or {"files": 1})
        ]

    def assert_flags(self, operations, *fragments):
        self.write("files", "0002_new.py", operations)
        messages = self.messages()
        self.assertEqual(len(messages), len(fragments), messages)
        for message, fragment in zip(messages, fragments, strict=True):
            self.assertIn(fragment, message)

    def assert_passes(self, operations):
        self.write("files", "0002_new.py", operations)
        self.assertEqual(self.messages(), [])


class RepositoryTests(unittest.TestCase):
    def test_the_repository_migrations_pass(self):
        self.assertEqual(check(), [])


class IndexTests(LockSafetyTests):
    def test_a_plain_index_on_the_media_table_fails(self):
        self.write("files", "0002_new.py", MEDIA_INDEX)

        [message] = self.messages()

        self.assertTrue(message.startswith("files/migrations/0002_new.py:"), message)
        self.assertIn("AddIndex on one of the largest tables, files.media blocks writes", message)
        self.assertIn("AddIndexConcurrently", message)

    def test_a_plain_index_passes_with_a_reason_above_it(self):
        self.assert_passes("# lock-safety-ok: media has 40 rows on this deployment\n" + MEDIA_INDEX)

    def test_a_plain_index_passes_with_a_reason_on_one_of_its_lines(self):
        self.assert_passes(
            MEDIA_INDEX.replace('name="media_title_idx"),', 'name="media_title_idx"),  # lock-safety-ok: tiny')
        )

    def test_an_opt_out_without_a_reason_fails(self):
        self.assert_flags(
            "# lock-safety-ok:\n" + MEDIA_INDEX, "needs a reason", "AddIndex on one of the largest tables"
        )

    def test_an_opt_out_covers_only_its_own_operation(self):
        self.assert_flags(
            '# lock-safety-ok: playlists stay small\nmigrations.AddIndex(model_name="playlist", '
            'index=models.Index(fields=["title"], name="pl_idx")),\n' + MEDIA_INDEX,
            "files.media",
        )

    def test_a_concurrent_index_passes(self):
        self.assert_passes(MEDIA_INDEX.replace("migrations.AddIndex", "AddIndexConcurrently"))

    def test_a_plain_index_on_any_existing_table_fails(self):
        self.assert_flags(
            'migrations.AddIndex(model_name="playlist", index=models.Index(fields=["title"], name="pl_idx")),',
            "AddIndex on files.playlist",
        )

    def test_an_index_on_a_table_the_same_migration_creates_passes(self):
        self.assert_passes(
            """
            migrations.CreateModel(name="Rating", fields=[("id", models.AutoField(primary_key=True))]),
            migrations.AddIndex(model_name="rating", index=models.Index(fields=["id"], name="rating_idx")),
            """
        )

    def test_a_field_that_brings_an_index_to_the_media_table_fails(self):
        self.assert_flags(
            """
            migrations.AddField(model_name="media", name="slug", field=models.CharField(max_length=20, db_index=True, null=True)),
            migrations.AddField(model_name="media", name="code", field=models.CharField(max_length=20, unique=True, null=True)),
            migrations.AddField(model_name="media", name="owner", field=models.ForeignKey(null=True, on_delete=models.CASCADE, to="users.user")),
            """,
            "files.media.slug builds an index",
            "files.media.code builds an index",
            "files.media.owner builds an index",
        )

    def test_a_field_without_an_index_or_on_a_small_table_passes(self):
        self.assert_passes(
            """
            migrations.AddField(model_name="media", name="owner", field=models.ForeignKey(db_index=False, null=True, on_delete=models.CASCADE, to="users.user")),
            migrations.AddField(model_name="playlist", name="slug", field=models.CharField(max_length=20, db_index=True, null=True)),
            """
        )

    def test_an_alter_field_that_adds_an_index_to_the_media_table_fails_and_one_that_keeps_it_passes(self):
        self.assert_flags(
            """
            migrations.AlterField(model_name="media", name="title", field=models.CharField(max_length=100, db_index=True)),
            migrations.AlterField(model_name="media", name="filename", field=models.CharField(max_length=200, db_index=True, help_text="x")),
            """,
            "AlterField files.media.title builds an index",
        )

    def test_an_index_inside_separate_database_and_state_is_checked(self):
        self.assert_flags(
            """
            migrations.SeparateDatabaseAndState(
                database_operations=[
                    migrations.AddIndex(model_name="media", index=models.Index(fields=["views"], name="v_idx")),
                ],
                state_operations=[],
            ),
            """,
            "AddIndex on one of the largest tables, files.media",
        )

    def test_a_concurrent_index_written_as_sql_passes(self):
        self.assert_passes(
            """
            migrations.SeparateDatabaseAndState(
                database_operations=[migrations.RunSQL("CREATE INDEX CONCURRENTLY v_idx ON files_media (views)")],
                state_operations=[
                    migrations.AddIndex(model_name="media", index=models.Index(fields=["views"], name="v_idx")),
                ],
            ),
            """
        )

    def test_indexes_that_a_field_class_brings_by_itself_are_flagged(self):
        self.assert_flags(
            """
            migrations.AddField(model_name="media", name="slug", field=models.SlugField(max_length=100, null=True)),
            migrations.AddField(model_name="media", name="twin", field=models.OneToOneField(db_index=False, null=True, on_delete=models.CASCADE, to="files.media")),
            migrations.AddField(model_name="media", name="label", field=models.SlugField(db_index=False, null=True)),
            """,
            "files.media.slug builds an index",
            "files.media.twin builds an index",
        )

    def test_a_change_between_a_plain_and_a_unique_index_fails(self):
        self.assert_flags(
            """
            migrations.AlterField(model_name="media", name="filename", field=models.CharField(max_length=200, db_index=True, unique=True)),
            migrations.AlterField(model_name="media", name="filename", field=models.CharField(max_length=200, unique=True)),
            migrations.AlterField(model_name="media", name="filename", field=models.CharField(max_length=200, db_index=True)),
            """,
            "files.media.filename builds an index",
            "files.media.filename builds an index",
        )

    def test_an_index_on_a_renamed_table_is_flagged_only_when_the_table_existed(self):
        index = 'migrations.AddIndex(model_name="collection", index=models.Index(fields=["id"], name="c_idx")),'
        rename = 'migrations.RenameModel(old_name="{}", new_name="Collection"),\n'
        self.assert_flags(rename.format("Playlist") + index, "AddIndex on files.collection")
        self.assert_passes(
            'migrations.CreateModel(name="Draft", fields=[("id", models.AutoField(primary_key=True))]),\n'
            + rename.format("Draft")
            + index
        )

    def test_database_operations_see_the_ones_before_them(self):
        rename = 'migrations.RenameField(model_name="media", old_name="title", new_name="headline")'
        shrink = 'migrations.AlterField(model_name="media", name="{}", field=models.CharField(max_length=50))'
        self.assert_flags(
            f"migrations.SeparateDatabaseAndState(database_operations=[{rename}, {shrink.format('headline')}], "
            f"state_operations=[{rename}, {shrink.format('headline')}]),",
            "files.media.headline shrinks max_length from 100 to 50",
        )
        self.assert_flags(
            f"migrations.SeparateDatabaseAndState(database_operations=[{rename}], state_operations=[]),\n"
            f"{shrink.format('title')},",
            "files.media.title shrinks max_length from 100 to 50",
        )


class CutoffTests(LockSafetyTests):
    def test_migrations_up_to_the_cutoff_are_not_checked(self):
        self.write("files", "0002_new.py", MEDIA_INDEX)

        self.assertEqual(self.messages({"files": 2}), [])

    def test_an_app_without_a_cutoff_is_checked_from_its_first_migration(self):
        self.write(
            "festival",
            "0001_initial.py",
            'migrations.CreateModel(name="Entry", fields=[("id", models.AutoField(primary_key=True))]),',
        )
        self.write(
            "festival",
            "0002_index.py",
            'migrations.AddIndex(model_name="entry", index=models.Index(fields=["id"], name="entry_idx")),',
        )

        self.assertEqual(len(self.messages()), 1)
        self.assertIn("AddIndex on festival.entry", self.messages()[0])


class ColumnRewriteTests(LockSafetyTests):
    def test_metadata_changes_pass(self):
        self.assert_passes(
            """
            migrations.AlterField(
                model_name="media",
                name="title",
                field=models.CharField(max_length=100, help_text="New", verbose_name="Name", blank=True, choices=[("a", "A")]),
            ),
            """
        )

    def test_shrinking_a_char_field_fails_and_growing_it_passes(self):
        self.assert_flags(
            """
            migrations.AlterField(model_name="media", name="title", field=models.CharField(max_length=50)),
            migrations.AlterField(model_name="playlist", name="title", field=models.CharField(max_length=200)),
            """,
            "files.media.title shrinks max_length from 100 to 50",
        )

    def test_a_limit_on_an_unlimited_char_field_fails_and_removing_a_limit_passes(self):
        self.write(
            "files",
            "0002_note.py",
            'migrations.AddField(model_name="media", name="note", field=models.CharField(max_length=None, null=True)),',
        )
        self.write(
            "files",
            "0003_limit.py",
            """
            migrations.AlterField(model_name="media", name="title", field=models.CharField(max_length=None)),
            migrations.AlterField(model_name="media", name="note", field=models.CharField(max_length=50, null=True)),
            """,
        )

        messages = self.messages()

        self.assertEqual(len(messages), 1, messages)
        self.assertIn("files.media.note shrinks max_length from unlimited to 50", messages[0])

    def test_changing_the_column_type_fails(self):
        self.assert_flags(
            'migrations.AlterField(model_name="media", name="views", field=models.BigIntegerField(default=0)),',
            "files.media.views changes the column from integer to bigint",
        )

    def test_char_to_text_and_same_type_subclasses_pass(self):
        self.assert_passes(
            """
            migrations.AlterField(model_name="media", name="title", field=models.TextField()),
            migrations.AlterField(model_name="media", name="media_file", field=files.models.ScopedFileField(max_length=500)),
            migrations.AlterField(model_name="media", name="views", field=models.PositiveIntegerField(default=0)),
            """
        )

    def test_a_field_is_compared_with_its_state_after_earlier_renames_and_additions(self):
        self.write(
            "files",
            "0002_rename.py",
            """
            migrations.RenameField(model_name="media", old_name="title", new_name="name"),
            migrations.AddField(model_name="playlist", name="code", field=models.CharField(max_length=40, null=True)),
            """,
        )
        self.write(
            "files",
            "0003_shrink.py",
            """
            migrations.AlterField(model_name="media", name="name", field=models.CharField(max_length=10)),
            migrations.AlterField(model_name="playlist", name="code", field=models.CharField(max_length=20, null=True)),
            """,
        )

        messages = self.messages()

        self.assertEqual(len(messages), 2, messages)
        self.assertIn("files.media.name shrinks max_length from 100 to 10", messages[0])
        self.assertIn("files.playlist.code shrinks max_length from 40 to 20", messages[1])


class ComputedDefaultTests(LockSafetyTests):
    def test_a_not_null_column_with_a_computed_default_fails(self):
        self.assert_flags(
            """
            migrations.AddField(model_name="playlist", name="uid", field=models.UUIDField(default=uuid.uuid4)),
            migrations.AddField(model_name="playlist", name="seen", field=models.DateTimeField(default=django.utils.timezone.now, null=False)),
            migrations.AddField(model_name="playlist", name="added", field=models.DateTimeField(auto_now_add=True)),
            migrations.AddField(model_name="playlist", name="token", field=models.CharField(default=make_token(), max_length=9)),
            """,
            "files.playlist.uid adds a NOT NULL column with default=uuid.uuid4",
            "default=django.utils.timezone.now",
            "auto_now_add=True",
            "default=make_token()",
        )

    def test_a_nullable_column_or_a_fixed_default_passes(self):
        self.assert_passes(
            """
            migrations.AddField(model_name="playlist", name="uid", field=models.UUIDField(default=uuid.uuid4, null=True)),
            migrations.AddField(model_name="playlist", name="count", field=models.IntegerField(default=0)),
            migrations.AddField(model_name="playlist", name="data", field=models.JSONField(default=dict)),
            migrations.AddField(
                model_name="playlist",
                name="since",
                field=models.DateTimeField(default=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc)),
            ),
            """
        )


if __name__ == "__main__":
    unittest.main()
