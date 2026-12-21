from django import forms


class HttpURLField(forms.URLField):
    """Read an address typed without a scheme as http. Django 6.0 reads it as https by default."""

    def __init__(self, **kwargs):
        super().__init__(assume_scheme="http", **kwargs)
