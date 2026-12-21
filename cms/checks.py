from django.conf import settings
from django.core.checks import Error, Tags, register
from django.core.checks import Warning as CheckWarning


@register(Tags.security, deploy=True)
def cors_allows_listed_origins_only(app_configs, **kwargs):
    allow_all = getattr(settings, "CORS_ALLOW_ALL_ORIGINS", settings.CORS_ORIGIN_ALLOW_ALL)
    if settings.DEBUG or not allow_all:
        return []
    return [
        Error(
            "CORS_ALLOW_ALL_ORIGINS lets every origin make cross-origin requests to this server.",
            hint="Unset CORS_ALLOW_ALL_ORIGINS and list the origins that need access in CORS_ALLOWED_ORIGINS.",
            id="cinemata.E001",
        )
    ]


@register(Tags.security, deploy=True)
def csp_blocks_violations(app_configs, **kwargs):
    if settings.DEBUG or not getattr(settings, "CSP_REPORT_ONLY", False):
        return []
    return [
        CheckWarning(
            "The Content Security Policy reports violations but blocks none of them.",
            hint="Set CSP_REPORT_ONLY=false once the reports show no violations (docs/security/Implementing_CSP.md).",
            id="cinemata.W001",
        )
    ]
