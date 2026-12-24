# -*- coding: utf-8 -*-
"""Доменный сервис item_browser использует общий CacheService и локализацию."""

import tempfile
import unittest
from pathlib import Path

from tests.support import SRC  # noqa: F401
from tests.helpers import write_text
from tests.item_domain_support import make_domain_ctx

from modules.item_browser.domain import (
    ItemCatalogService,
    ItemDomainService,
    ItemIconService,
)
from core.cache.service import CacheService
from core.catalogs.localization import LocalizationIndex
from core.localization import LocalizationService


class ItemDomainCacheTest(unittest.TestCase):
    def test_domain_services_share_composition_cache_and_localization(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cache = CacheService()
            localization = LocalizationService(cache_service=cache)
            localization_index = LocalizationIndex()
            ctx = make_domain_ctx(
                root,
                cache_service=cache,
                localization=localization,
                localization_index=localization_index,
            )
            feature = ItemDomainService(ctx)

            self.assertIs(feature.localization, ctx.localization)
            self.assertIs(feature.catalog._cache, ctx.cache)
            self.assertIs(feature.icons._cache, ctx.cache)
            self.assertIs(ctx.cache._service, cache)

            configs = root / "configs"
            write_text(
                configs / "text" / "eng" / "en.xml",
                '<string_table>\n'
                '  <string id="st_name"><text>Name</text></string>\n'
                "</string_table>\n",
            )
            first = feature.localization_set(
                type(
                    "Forest",
                    (),
                    {"scan_dir": configs},
                )()
            )
            second = ctx.localization.build_index(
                ctx.localization.load(config_dir=configs)
            )

            self.assertEqual(
                ctx.localization.index_text(first, "st_name"),
                "Name",
            )
            self.assertEqual(
                ctx.localization.index_text(second, "st_name"),
                "Name",
            )
            stats = cache.stats()["namespaces"]["localization"]
            self.assertEqual(stats["computes"], 1)
            self.assertGreaterEqual(stats["hits"], 1)

    def test_domain_services_require_sdk_context(self):
        with self.assertRaises(AttributeError):
            ItemCatalogService(object())
        with self.assertRaises(AttributeError):
            ItemIconService(object())


if __name__ == "__main__":
    unittest.main()
