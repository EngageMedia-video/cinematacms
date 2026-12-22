"""Category, topic, tag, language and country pages and REST APIs."""

from django.db import models
from django.shortcuts import render
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from cms.openapi import paginated

from .. import lists
from ..models import Category, ContentSensitivity, Language, Media, MediaCountry, MediaLanguage, Tag, Topic
from ..serializers import (
    CategorySerializer,
    ContentSensitivitySerializer,
    MediaLanguageSerializer,
    TagSerializer,
    TopicSerializer,
)


def countries(request):
    context = {}
    countries = [country[1] for country in lists.video_countries]
    context["countries"] = countries
    return render(request, "cms/countries.html", context)


def languages(request):
    context = {}
    languages = MediaLanguage.objects.order_by("title")
    context["languages"] = languages
    return render(request, "cms/languages.html", context)


def categories(request):
    context = {}
    return render(request, "cms/categories.html", context)


def tags(request):
    context = {}
    return render(request, "cms/tags.html", context)


def topics(request):
    context = {}
    return render(request, "cms/topics.html", context)


class CategoryList(APIView):
    @extend_schema(responses=CategorySerializer(many=True))
    def get(self, request, format=None):
        categories = Category.objects.filter().order_by("title")
        serializer = CategorySerializer(categories, many=True, context={"request": request})
        ret = serializer.data
        return Response(ret)


class TopicList(APIView):
    @extend_schema(responses=TopicSerializer(many=True))
    def get(self, request, format=None):
        topics = Topic.objects.filter().order_by("title")
        serializer = TopicSerializer(topics, many=True, context={"request": request})
        ret = serializer.data
        return Response(ret)


class ContentSensitivityList(APIView):
    @extend_schema(responses=ContentSensitivitySerializer(many=True))
    def get(self, request, format=None):
        sensitivities = ContentSensitivity.objects.all().order_by("title")
        serializer = ContentSensitivitySerializer(sensitivities, many=True, context={"request": request})
        return Response(serializer.data)


class MediaLanguageList(APIView):
    """
    Enhanced API view that serves languages from database into the 'languages' page.
    This view retrieves languages that have a non-empty listings_thumbnail and a media_count greater than zero.
    """

    @extend_schema(responses=MediaLanguageSerializer(many=True))
    def get(self, request, format=None):
        languages = MediaLanguage.objects.filter(media_count__gt=0).order_by("title")
        serializer = MediaLanguageSerializer(languages, many=True, context={"request": request})
        ret = serializer.data
        return Response(ret)


class MediaCountryList(APIView):
    def get(self, request, format=None):
        country_counts = dict(
            Media.objects.listed()
            .exclude(media_country__isnull=True)
            .exclude(media_country="")
            .values("media_country")
            .annotate(media_count=models.Count("id"))
            .values_list("media_country", "media_count")
        )
        stored_countries = {country.title: country for country in MediaCountry.objects.filter()}
        ret = []

        for code, title in lists.video_countries:
            stored_country = stored_countries.pop(title, None)
            ret.append(
                {
                    "title": title,
                    "thumbnail_url": stored_country.thumbnail_url if stored_country else None,
                    "media_count": country_counts.get(code, stored_country.media_count if stored_country else 0),
                }
            )

        for stored_country in stored_countries.values():
            ret.append(
                {
                    "title": stored_country.title,
                    "thumbnail_url": stored_country.thumbnail_url,
                    "media_count": stored_country.media_count,
                }
            )

        ret.sort(key=lambda country: country["title"])
        return Response(ret)


class TagList(APIView):
    @extend_schema(responses=paginated(TagSerializer))
    def get(self, request, format=None):
        tags = (
            Tag.objects.exclude(listings_thumbnail=None)
            .exclude(listings_thumbnail="")
            .filter()
            .order_by("-media_count")
        )
        pagination_class = api_settings.DEFAULT_PAGINATION_CLASS
        paginator = pagination_class()
        page = paginator.paginate_queryset(tags, request)
        serializer = TagSerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)


class SubtitleLanguageList(APIView):
    def get(self, request, format=None):
        languages = (
            Language.objects.exclude(code__in=["automatic", "automatic-translation"])
            .order_by("title")
            .values("code", "title")
        )
        return Response(list(languages))
