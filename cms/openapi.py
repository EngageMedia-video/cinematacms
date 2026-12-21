"""OpenAPI schema helpers for the APIViews that build their own responses."""

from drf_spectacular.utils import inline_serializer
from rest_framework import serializers


def paginated(serializer_class):
    """The envelope ``PageNumberPagination.get_paginated_response`` wraps rows of ``serializer_class`` in.

    ``count`` is optional because ``FastPaginationWithoutCount`` leaves it out.
    """
    return inline_serializer(
        name=f"Paginated{serializer_class.__name__.removesuffix('Serializer')}List",
        fields={
            "count": serializers.IntegerField(required=False),
            "next": serializers.URLField(allow_null=True),
            "previous": serializers.URLField(allow_null=True),
            "results": serializer_class(many=True),
        },
    )
