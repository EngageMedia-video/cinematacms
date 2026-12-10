from pathlib import Path

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from PIL import Image, UnidentifiedImageError

from .models import TinyMCEMedia

# Uploaded files are public, and the server picks the content type from the
# extension, so the stored name takes its extension from the decoded format.
IMAGE_EXTENSIONS = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "WEBP": "webp"}


def image_extension(file_obj):
    try:
        with Image.open(file_obj) as image:
            image.verify()
            extension = IMAGE_EXTENSIONS.get(image.format)
    except UnidentifiedImageError, OSError, SyntaxError, ValueError:
        return None
    finally:
        file_obj.seek(0)
    return extension


# TinyMCE's default upload request sends no CSRF token. The session cookie is
# SameSite=Lax by default, so another site cannot post with it.
@csrf_exempt
@require_POST
def upload_image(request):
    """Store an image for the admin page editor, the only place TinyMCE runs."""
    user = request.user
    if not (user.is_authenticated and user.is_staff and user.has_perm("files.change_page")):
        return JsonResponse({"error": "Permission denied"}, status=403)

    file_obj = request.FILES.get("file")
    extension = image_extension(file_obj) if file_obj else None
    if extension is None:
        return JsonResponse({"error": "Upload a JPEG, PNG, GIF or WebP image"}, status=400)

    original_filename = file_obj.name
    file_obj.name = f"{Path(original_filename).stem[:100] or 'image'}.{extension}"
    media = TinyMCEMedia.objects.create(
        file=file_obj,
        file_type="image",
        original_filename=original_filename,
        user=user,
    )
    return JsonResponse({"location": media.url})
