from django.apps import AppConfig


class FilesConfig(AppConfig):
    name = "files"

    def ready(self):
        from django.contrib.auth.signals import user_logged_out

        from files.image_decoders import restrict_pillow_decoders
        from files.metrics import validate_telemetry_settings
        from files.token_utils import revoke_tokens_on_logout

        validate_telemetry_settings()
        restrict_pillow_decoders()
        user_logged_out.connect(revoke_tokens_on_logout, dispatch_uid="files.revoke_tokens_on_logout")
