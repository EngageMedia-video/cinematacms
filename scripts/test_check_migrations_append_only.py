import unittest

from scripts.check_migrations_append_only import changed_migrations


class MigrationsAppendOnlyTests(unittest.TestCase):
    def test_a_new_migration_passes(self):
        self.assertEqual(changed_migrations("A\tfiles/migrations/0090_add_field.py\n"), [])

    def test_an_edited_deleted_or_renamed_migration_fails(self):
        output = (
            "M\tfiles/migrations/0012_initial_data.py\n"
            "D\tusers/migrations/0003_remove_field.py\n"
            "R100\tfiles/migrations/0013_old.py\tfiles/migrations/0013_new.py\n"
        )
        self.assertEqual(
            changed_migrations(output),
            [
                "files/migrations/0012_initial_data.py: edited",
                "users/migrations/0003_remove_field.py: deleted",
                "files/migrations/0013_old.py: renamed",
            ],
        )

    def test_other_files_and_package_markers_pass(self):
        output = "M\tfiles/views.py\nM\tfiles/migrations/__init__.py\nM\tdocs/migrations/notes.md\n"
        self.assertEqual(changed_migrations(output), [])


if __name__ == "__main__":
    unittest.main()
