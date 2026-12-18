from __future__ import annotations

import re

import pytest

from app.config import netlify_preview_origin_regex, parse_frontend_origins


def test_parse_frontend_origins_splits_trims_and_normalizes():
    assert parse_frontend_origins(
        " http://localhost:3000/ , https://my-site.netlify.app///,http://localhost:3000 "
    ) == ["http://localhost:3000", "https://my-site.netlify.app"]


@pytest.mark.parametrize(
    "origin",
    ["*", "https://example.com/path", "https://user:password@example.com", "ftp://example.com"],
)
def test_parse_frontend_origins_rejects_non_origins(origin):
    with pytest.raises(ValueError):
        parse_frontend_origins(origin)


def test_netlify_preview_regex_only_matches_one_sites_deploy_previews():
    origin_regex = re.compile(netlify_preview_origin_regex("my-site"))

    assert origin_regex.fullmatch("https://deploy-preview-123--my-site.netlify.app")
    assert not origin_regex.fullmatch("https://my-site.netlify.app")
    assert not origin_regex.fullmatch("https://deploy-preview-123--other-site.netlify.app")
    assert not origin_regex.fullmatch("https://deploy-preview-x--my-site.netlify.app")
