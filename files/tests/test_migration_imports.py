import ast
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase


def imports_current_models(tree, app_labels):
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            aliases = [alias.name for alias in node.names]
            if node.level and (module.endswith("models") or "models" in aliases):
                return True
            names = [module] + [f"{module}.{alias}" for alias in aliases]
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        else:
            continue
        if any(name.split(".")[0] in app_labels and name.endswith(".models") for name in names):
            return True
    return False


class DataMigrationImportTests(SimpleTestCase):
    def test_data_migrations_load_historical_models(self):
        """RunPython code that imports the current model class breaks once the model changes."""
        base = Path(settings.BASE_DIR).resolve()
        local_configs = [
            config
            for config in apps.get_app_configs()
            if Path(config.path).resolve().is_relative_to(base)
            and "site-packages" not in Path(config.path).resolve().parts
        ]
        app_labels = {config.name.split(".")[0] for config in local_configs}
        offenders = []
        for config in local_configs:
            for migration in sorted(Path(config.path, "migrations").glob("[0-9]*.py")):
                source = migration.read_text()
                if "RunPython" in source and imports_current_models(ast.parse(source), app_labels):
                    offenders.append(str(migration.relative_to(base)))
        self.assertEqual(offenders, [], "Use apps.get_model() inside RunPython functions")
