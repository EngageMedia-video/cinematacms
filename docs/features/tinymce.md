# TinyMCE Editor Configuration

This document describes how TinyMCE is configured in Cinemata CMS and how to manage its updates.

## Current Configuration

Cinemata CMS uses `django-tinymce` version 5.0.0, currently resolved from the upstream release commit to keep installs reproducible.

`django-tinymce` provides the form widget only. The editor itself is TinyMCE 8.11.1, served from `static/lib/tinymce/8.11.1/`. `TINYMCE_JS_URL` in `cms/settings.py` points to it, because the TinyMCE 7.8.0 that `django-tinymce` bundles has known XSS advisories. See [Upgrading TinyMCE](#upgrading-tinymce).

TinyMCE 8 is read-only without a license key. `"license_key": "gpl"` selects the GPL-2.0-or-later license.

The configuration is defined in `cms/settings.py` under the `TINYMCE_DEFAULT_CONFIG` setting.

### Key Features

- Image upload for staff with the `files.change_page` permission. The upload
  accepts JPEG, PNG, GIF and WebP, and stores the file with the extension of
  its decoded format
- Custom upload handlers that store files in the `TinyMCEMedia` model
- Automatic file management through Django Admin
- User tracking for uploaded files

### Configuration Details

The current TinyMCE configuration includes:

```python
TINYMCE_DEFAULT_CONFIG = {
    "license_key": "gpl",
    "theme": "silver",
    "height": 500,
    "resize": "both",
    "menubar": "file edit view insert format tools table help",
    "menu": {
        "format": {
            "title": "Format",
            "items": "bold italic underline strikethrough superscript subscript code | "
            "blocks fontfamily fontsize align lineheight | "
            "forecolor backcolor removeformat",
        },
    },
    "plugins": "advlist,autolink,autosave,lists,link,image,charmap,print,preview,anchor,"
    "searchreplace,visualblocks,code,fullscreen,insertdatetime,media,table,paste,directionality,"
    "code,help,wordcount,emoticons,file,image,media",
    "toolbar": "undo redo | code preview |  "
    "bold italic | alignleft aligncenter "
    "alignright alignjustify ltr rtl | bullist numlist outdent indent | "
    "removeformat | restoredraft help | image media",
    "branding": False,  # remove branding
    "promotion": False,  # remove promotion
    "content_css": "/static/lib/tinymce/tinymce_editor.css",  # extra css to load on the body of the editor
    "body_class": "page-main-inner custom-page-wrapper",  # class of the body element in tinymce
    "block_formats": "Paragraph=p; Heading 1=h1; Heading 2=h2; Heading 3=h3;",
    "formats": {  # customize h2 to always have emphasis-large class
        "h2": {"block": "h2", "classes": "emphasis-large"},
    },
    "font_family_formats": (
        "Inter='Inter',sans-serif;Barlow Semi Condensed='Barlow Semi Condensed',sans-serif;"
    ),
    "font_css": "/static/lib/Inter/inter.css,/static/lib/BarlowSemiCondensed/barlow-semi-condensed.css",
    "font_size_formats": "16px 24px 32px",
    "images_upload_url": "/tinymce/upload/",
    "images_upload_handler": "tinymce.views.upload_image",
    "automatic_uploads": True,
    "file_picker_types": "image",
    "paste_data_images": True,
    "paste_as_text": False,
    "paste_enable_default_filters": True,
    "paste_word_valid_elements": "b,strong,i,em,h1,h2,h3,h4,h5,h6,p,br,a,ul,ol,li",
    "paste_retain_style_properties": "all",
    "paste_remove_styles": False,
    "paste_merge_formats": True,
}
```

## Using TinyMCE Features

### Text Formatting
- **Basic Formatting**: Use the toolbar buttons for bold, italic, and text alignment
- **Lists**: Create bulleted and numbered lists using the list buttons
- **Indentation**: Use the indent/outdent buttons to adjust text hierarchy
- **Text Direction**: Switch between LTR and RTL text direction for multilingual content
- **Collapsible Sections (Accordion)**: Use the accordion button to insert a collapsible `<details>`/`<summary>` section — type the always-visible heading on the summary line and the collapsible content below it. New sections are inserted expanded; toggle a section closed in the editor before saving to make it collapsed by default on the published page

### Media Management
1. **Inserting Images**:
   - Click the image button in the toolbar
   - Choose to upload a new image or use the url of an existing image
   - Set image properties (size, alignment, alt text)
   - Click "Insert" to add to content
   - You may also drag and drop an image to upload it and right-click to edit properties

2. **Inserting Media**:
   To insert media like videos, it is advised that you use the embed option.
   - Click the media button in the toolbar
   - Click `embed` and paste the embed code of the media you want to insert
   - Click "Insert" to add to content

3. **Managing Uploaded Files**:
   - All uploaded files are accessible through Django Admin
   - Navigate to "TinyMCE Media" section
   - View, search, and manage all uploaded files
   - Track upload dates and user information

### Advanced Features
- **Code View**: Click the "code" button to edit HTML directly
- **Preview**: Use the preview button to see how content will appear
- **Fullscreen**: Toggle fullscreen mode for better editing experience
- **Undo/Redo**: Use the undo/redo buttons to manage changes
- **Search/Replace**: Find and replace text within the editor

## Media Upload Handling

Files uploaded through TinyMCE are stored in the `TinyMCEMedia` model, which provides:

- File storage in the `tinymce_media/` directory
- Original filename preservation
- Upload timestamp
- User association (if authenticated)
- Admin interface integration

## Upgrading TinyMCE

Dependabot and `npm audit` do not check the files in `static/lib/tinymce/`. Check the [TinyMCE security advisories](https://github.com/tinymce/tinymce/security/advisories) for new releases.

1. From the repository root, download the release and copy the files that the editor loads. `npm pack` checks the download against the registry hash.

   ```bash
   VERSION=8.11.1
   WORK=$(mktemp -d)
   npm pack "tinymce@$VERSION" --pack-destination "$WORK"
   tar -xzf "$WORK/tinymce-$VERSION.tgz" -C "$WORK"
   rsync -rm --include='*/' --include='*.min.js' --include='*.min.css' \
     --include='/plugins/*/js/**' --include='/license.md' --include='/notices.txt' \
     --exclude='*' "$WORK/package/" "static/lib/tinymce/$VERSION/"
   ```

2. Change the version in `TINYMCE_JS_URL` and delete the old version directory.
3. If the release fixes an advisory, raise `MINIMUM_SAFE_VERSION` in `files/tests/test_page_admin_editor.py`.
4. Run `make test TEST_ARGS=files.tests.test_page_admin_editor`.
5. In the admin, edit and save a page that has an image, a media embed, and an accordion. Check the published page.

To check that the committed files match the npm release, delete the version directory and run step 1 for the current version. `git status` must show no changes.

The npm package has no translations. The admin runs in English only. If you enable another admin language, add its TinyMCE language file to `langs/` in the version directory.

## Upgrading django-tinymce

**Important**: The current installation uses a specific Git commit. When upgrading or switching to the PyPI release, follow these steps:

1. **Check PyPI Version**
   - Visit [django-tinymce on PyPI](https://pypi.org/project/django-tinymce/)
   - Verify the latest stable version
   - Review release notes for breaking changes

2. **Update Dependencies**
   - Remove the Git source from `pyproject.toml` and `requirements.txt`:
   ```toml
   # Remove this section
   [tool.uv.sources]
   django-tinymce = { git = "https://github.com/jazzband/django-tinymce.git", rev = "6b413f4e9bdedb9268c8ef25886fdfc994780097" }
   ```
   In `requirements.txt`, remove this section:
   ```
   ...
   django-tinymce @ git+https://github.com/jazzband/django-tinymce.git@6b413f4e9bdedb9268c8ef25886fdfc994780097
   ...
   ```
   - Add the PyPI version:
   In `pyproject.toml`, update the dependencies section:
   ```toml
   dependencies = [
       "django-tinymce==NEW_VERSION",  # Replace with latest stable version
   ]
   ```
   In `requirements.txt`, remove the Git source:
   ```txt
   ...
   django-tinymce==NEW_VERSION
   ...
   ```

3. **Configuration Updates**
   - Review the new version's configuration options
   - Update `TINYMCE_DEFAULT_CONFIG` if needed
   - Test all editor features after configuration changes

4. **Migration Steps**
   - Create a new branch for the upgrade
   - Update the package
   - Run tests
   - Update documentation
   - Deploy to staging
   - Verify functionality
   - Deploy to production
## Customizing TinyMCE

### Adding New Plugins

1. Add the plugin name to the `plugins` list in `TINYMCE_DEFAULT_CONFIG`
2. Add the plugin's toolbar buttons to the `toolbar` configuration
3. Configure any plugin-specific settings

### Modifying Upload Behavior

The upload handlers are defined in `files/tinymce_handlers.py`. To modify upload behavior:

1. Update the handler functions
2. Modify the `TinyMCEMedia` model if needed
3. Update the admin interface configuration

### Styling and UI Customization

TinyMCE's appearance can be customized through:

1. CSS overrides in your templates
2. Theme modifications
3. Custom toolbar configurations

## Troubleshooting

### Common Issues

1. **Upload Failures**
   - TinyMCE only allows images to be uploaded. Make sure that you are only uploading images.
   - Check if you have write permissions for `media/tinymce_media` using
   ```bash
   ls -la media/tinymce_media
   ```
   If the directory does not exist, create it with the following command:
   ```bash
   mkdir -p media/tinymce_media
   ```

2. **Editor Not Loading**
   - Verify static files are served correctly. You can run the following commands to ensure that static files are served correctly:
   ```python
   python manage.py collectstatic --noinput
   ```
   or
   ```python
   uv run manage.py collectstatic --noinput
   ```

### Getting Help

- [django-tinymce Documentation](https://django-tinymce.readthedocs.io/)
- [TinyMCE Documentation](https://www.tiny.cloud/docs/)
- [GitHub Issues](https://github.com/jazzband/django-tinymce/issues)
