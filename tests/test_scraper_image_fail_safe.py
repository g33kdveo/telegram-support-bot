import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from scraper import (
    IMAGE_ALL_FAIL_CHECK_COUNT,
    IMAGE_DOWNLOAD_BATCH_SIZE,
    IMAGE_DOWNLOAD_CONCURRENCY,
    RogersRoofingScraper,
    _parse_retry_after,
    _apply_cached_image_references,
    _fetch_image_variants,
)


class ScraperImageSafetyTests(unittest.TestCase):
    def test_image_downloads_run_in_bounded_batches(self):
        self.assertGreater(IMAGE_DOWNLOAD_BATCH_SIZE, 0)
        self.assertEqual(IMAGE_DOWNLOAD_CONCURRENCY, 5)
        self.assertLessEqual(IMAGE_DOWNLOAD_BATCH_SIZE, IMAGE_DOWNLOAD_CONCURRENCY)
        self.assertLessEqual(IMAGE_DOWNLOAD_BATCH_SIZE, 100)
        self.assertGreater(IMAGE_ALL_FAIL_CHECK_COUNT, IMAGE_DOWNLOAD_BATCH_SIZE)

    def test_retry_after_parses_seconds_and_missing_values(self):
        self.assertEqual(_parse_retry_after("45"), 45)
        self.assertIsNone(_parse_retry_after(None))

    def test_concrete_size_format_uses_source_size_without_size_guesses(self):
        scraper = RogersRoofingScraper()
        variants = scraper._get_image_url_variants(
            "x375-015-1791589213355.png.webp",
            "/uploads/products/",
        )

        self.assertEqual(
            variants,
            [
                "https://img.chadsflooring.bz/products/x375-015-1791589213355.png.webp",
                "https://img.chadsflooring.bz/products/x375-015-1791589213355.webp",
            ],
        )

    def test_concrete_size_original_url_is_tried_before_extension_fallback(self):
        scraper = RogersRoofingScraper()
        variants = scraper._get_image_url_variants(
            "x375-product.jpg.webp",
            "/products/",
        )

        self.assertEqual(variants[0], "https://img.chadsflooring.bz/products/x375-product.jpg.webp")
        self.assertEqual(variants[-1], "https://img.chadsflooring.bz/products/x375-product.webp")

    def test_sizeless_source_tries_original_first_then_quality_guesses(self):
        scraper = RogersRoofingScraper()
        variants = scraper._get_image_url_variants("AW4A5015.webp", "/products/")

        self.assertEqual(variants[0], "https://img.chadsflooring.bz/products/AW4A5015.webp")
        self.assertIn("x950-AW4A5015.webp", variants[1])
        self.assertIn("AW4A5015.jpg.webp", variants[-2])
        self.assertIn("AW4A5015.png.webp", variants[-1])

    def test_products_path_uses_image_cdn(self):
        scraper = RogersRoofingScraper()

        self.assertEqual(
            scraper._resolve_image_url("/products/x250-AW4A5015.webp", "/products/"),
            "https://img.chadsflooring.bz/products/x250-AW4A5015.webp",
        )

    def test_bare_filename_uses_image_cdn_path(self):
        scraper = RogersRoofingScraper()

        self.assertEqual(
            scraper._resolve_image_url("x250-AW4A5015.webp", "/"),
            "https://img.chadsflooring.bz/products/x250-AW4A5015.webp",
        )

    def test_successful_downloads_are_used_by_group_and_variant_images(self):
        groups = [{
            "imgs": {"main": "group-image"},
            "products": [{"images": ["variant-image", {"unsupported": True}]}],
        }]

        _apply_cached_image_references(
            groups,
            {"group-image": "group.webp", "variant-image": "variant.webp"},
        )

        self.assertEqual(groups[0]["imgs"]["main"], "__cached__:group.webp")
        self.assertEqual(
            groups[0]["products"][0]["images"],
            ["__cached__:variant.webp", {"unsupported": True}],
        )


class ScraperImageBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_skips_to_original_after_two_variant_404s(self):
        class Response:
            def __init__(self, status_code, content_type, content=b""):
                self.status_code = status_code
                self.is_success = status_code == 200
                self.headers = {"Content-Type": content_type}
                self.content = content

        class FakeClient:
            def __init__(self):
                self.responses = [
                    Response(404, "text/html"),
                    Response(404, "text/html"),
                    Response(200, "image/webp", b"x" * 900),
                ]
                self.requested = []

            async def get(self, url):
                self.requested.append(url)
                return self.responses.pop(0)

        original = "https://img.chadsflooring.bz/products/x250-photo.webp"
        variants = [
            "https://img.chadsflooring.bz/products/x950-photo.webp",
            "https://img.chadsflooring.bz/products/x750-photo.webp",
            "https://img.chadsflooring.bz/products/x450-photo.webp",
            original,
        ]
        client = FakeClient()
        image_bytes, chosen_url, error, rate_limited, retry_after = await _fetch_image_variants(
            client,
            variants,
            original_url=original,
        )

        self.assertEqual(image_bytes, b"x" * 900)
        self.assertEqual(chosen_url, original)
        self.assertIsNone(error)
        self.assertFalse(rate_limited)
        self.assertIsNone(retry_after)
        self.assertEqual(client.requested, [variants[0], variants[1], original])

    async def test_extension_failsafe_rescues_image_at_same_size(self):
        class Response:
            def __init__(self, status_code, content_type, content=b""):
                self.status_code = status_code
                self.is_success = status_code == 200
                self.headers = {"Content-Type": content_type}
                self.content = content

        class FakeClient:
            def __init__(self):
                self.responses = [
                    Response(404, "text/html"),
                    Response(200, "image/webp", b"rescued" * 200),
                ]
                self.requested = []

            async def get(self, url):
                self.requested.append(url)
                return self.responses.pop(0)

        scraper = RogersRoofingScraper()
        variants = scraper._get_image_url_variants("x250-photo.jpg.webp", "/products/")
        original = "https://img.chadsflooring.bz/products/x250-photo.jpg.webp"
        client = FakeClient()
        image_bytes, chosen_url, error, rate_limited, retry_after = await _fetch_image_variants(
            client,
            variants,
            original_url=original,
        )

        self.assertEqual(image_bytes, b"rescued" * 200)
        self.assertEqual(chosen_url, "https://img.chadsflooring.bz/products/x250-photo.webp")
        self.assertIsNone(error)
        self.assertFalse(rate_limited)
        self.assertIsNone(retry_after)
        self.assertEqual(len(client.requested), 2)

    async def test_fetch_image_variants_reports_retry_after(self):
        class Response:
            status_code = 429
            is_success = False
            headers = {"Content-Type": "text/plain", "Retry-After": "45"}
            content = b"rate limited"

        class FakeClient:
            async def get(self, _url):
                return Response()

        result = await _fetch_image_variants(
            FakeClient(),
            ["https://img.chadsflooring.bz/products/limited.webp"],
        )

        self.assertIsNone(result[0])
        self.assertTrue(result[3])
        self.assertEqual(result[4], 45)

    async def test_download_continues_after_individual_failures(self):
        groups = [{"imgs": {"main": f"x750-image{index}.webp"}} for index in range(35)]
        fetched = []

        async def fake_fetch(_client, variants, original_url=None):
            image_url = variants[0]
            fetched.append(image_url)
            image_index = int(image_url.rsplit("image", 1)[1].split(".", 1)[0])
            if image_index < 3:
                return None, None, "404 image not found", False, None
            return b"image-bytes" * 60, image_url, None, False, None

        scraper = RogersRoofingScraper()

        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_dir = os.path.join(temp_dir, "legacy")
            with patch("scraper.DATA_DIR", temp_dir), patch(
                "scraper.LEGACY_IMAGE_CACHE_DIR", legacy_dir
            ), patch("scraper.IMAGE_DOWNLOAD_BATCH_DELAY_SECONDS", 0), patch(
                "scraper._fetch_image_variants", side_effect=fake_fetch
            ):
                await scraper._download_images(None, groups, "/uploads/products/")

        self.assertEqual(len(fetched), 35)
        self.assertEqual(groups[2]["imgs"]["main"], "x750-image2.webp")
        self.assertTrue(groups[3]["imgs"]["main"].startswith("__cached__:"))
        self.assertTrue(groups[34]["imgs"]["main"].startswith("__cached__:"))

    async def test_stops_early_when_initial_images_all_fail(self):
        groups = [{"imgs": {"main": f"x750-image{index}.webp"}} for index in range(200)]
        fetched = []

        async def fake_fetch(_client, variants, original_url=None):
            fetched.append(variants[0])
            return None, None, "404 image not found", False, None

        scraper = RogersRoofingScraper()

        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_dir = os.path.join(temp_dir, "legacy")
            with patch("scraper.DATA_DIR", temp_dir), patch(
                "scraper.LEGACY_IMAGE_CACHE_DIR", legacy_dir
            ), patch("scraper.IMAGE_DOWNLOAD_BATCH_DELAY_SECONDS", 0), patch(
                "scraper._fetch_image_variants", side_effect=fake_fetch
            ):
                await scraper._download_images(None, groups, "/uploads/products/")

        expected_count = (
            (IMAGE_ALL_FAIL_CHECK_COUNT + IMAGE_DOWNLOAD_BATCH_SIZE - 1)
            // IMAGE_DOWNLOAD_BATCH_SIZE
            * IMAGE_DOWNLOAD_BATCH_SIZE
        )
        self.assertEqual(len(fetched), expected_count)

    async def test_image_host_429_defers_remaining_images_without_waiting(self):
        groups = [{"imgs": {"main": f"x750-image{index}.webp"}} for index in range(200)]
        fetched = []

        async def fake_fetch(_client, variants, original_url=None):
            fetched.append(variants[0])
            return None, variants[0], "429", True, 45

        scraper = RogersRoofingScraper()

        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_dir = os.path.join(temp_dir, "legacy")
            with patch("scraper.DATA_DIR", temp_dir), patch(
                "scraper.LEGACY_IMAGE_CACHE_DIR", legacy_dir
            ), patch("scraper.IMAGE_DOWNLOAD_BATCH_DELAY_SECONDS", 0), patch(
                "scraper._fetch_image_variants", side_effect=fake_fetch
            ), patch("scraper.asyncio.sleep", new_callable=AsyncMock) as sleep:
                await scraper._download_images(None, groups, "/uploads/products/")
                sleep.assert_not_awaited()
                with open(
                    os.path.join(temp_dir, "image_rate_limit.json"),
                    "r",
                    encoding="utf-8",
                ) as state_file:
                    cooldown_state = json.load(state_file)

        self.assertEqual(len(fetched), IMAGE_DOWNLOAD_BATCH_SIZE)
        self.assertEqual(cooldown_state["max_concurrency"], 2)

    async def test_saved_image_cooldown_defers_without_waiting_or_requesting(self):
        groups = [{"imgs": {"main": "x750-after-cooldown.webp"}}]
        fetch = AsyncMock(
            return_value=(
                b"image-bytes" * 60,
                "https://img.chadsflooring.bz/products/x750-after-cooldown.webp",
                None,
                False,
                None,
            )
        )
        scraper = RogersRoofingScraper()

        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_dir = os.path.join(temp_dir, "legacy")
            cooldown_path = os.path.join(temp_dir, "image_rate_limit.json")
            with open(cooldown_path, "w", encoding="utf-8") as state_file:
                json.dump(
                    {
                        "retry_after_until": time.time() + 30,
                        "consecutive_rate_limits": 1,
                    },
                    state_file,
                )
            with patch("scraper.DATA_DIR", temp_dir), patch(
                "scraper.LEGACY_IMAGE_CACHE_DIR", legacy_dir
            ), patch("scraper._fetch_image_variants", fetch), patch(
                "scraper.asyncio.sleep", new_callable=AsyncMock
            ) as sleep:
                await scraper._download_images(None, groups, "/products/")

            sleep.assert_not_awaited()
            self.assertTrue(os.path.exists(cooldown_path))

        fetch.assert_not_awaited()
        self.assertEqual(groups[0]["imgs"]["main"], "x750-after-cooldown.webp")

    async def test_429_reduces_concurrency_and_ends_the_image_pass(self):
        groups = [{"imgs": {"main": f"x750-limited{index}.webp"}} for index in range(100)]
        fetched = []
        batch_max_concurrency = {}
        active_requests = 0
        real_sleep = asyncio.sleep

        async def fake_fetch(_client, variants, original_url=None):
            nonlocal active_requests
            batch_index = len(fetched) // IMAGE_DOWNLOAD_BATCH_SIZE
            active_requests += 1
            batch_max_concurrency[batch_index] = max(
                batch_max_concurrency.get(batch_index, 0), active_requests
            )
            fetched.append(variants[0])
            await real_sleep(0)
            active_requests -= 1
            return None, variants[0], "429", True, None

        scraper = RogersRoofingScraper()

        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_dir = os.path.join(temp_dir, "legacy")
            cooldown_path = os.path.join(temp_dir, "image_rate_limit.json")
            with patch("scraper.DATA_DIR", temp_dir), patch(
                "scraper.LEGACY_IMAGE_CACHE_DIR", legacy_dir
            ), patch("scraper.IMAGE_DOWNLOAD_BATCH_DELAY_SECONDS", 0), patch(
                "scraper._fetch_image_variants", side_effect=fake_fetch
            ), patch("scraper.asyncio.sleep", new_callable=AsyncMock) as sleep:
                await scraper._download_images(None, groups, "/products/")

            with open(cooldown_path, "r", encoding="utf-8") as state_file:
                cooldown_state = json.load(state_file)

        self.assertEqual(len(fetched), IMAGE_DOWNLOAD_BATCH_SIZE)
        self.assertEqual(batch_max_concurrency, {0: 5})
        sleep.assert_not_awaited()
        self.assertEqual(cooldown_state["max_concurrency"], 2)

    async def test_retry_after_expiry_keeps_lower_concurrency_and_increases_backoff(self):
        groups = [{"imgs": {"main": f"x750-limited{index}.webp"}} for index in range(10)]
        active_requests = 0
        max_active_requests = 0
        real_sleep = asyncio.sleep
        scraper = RogersRoofingScraper()

        async def fake_fetch(_client, variants, original_url=None):
            nonlocal active_requests, max_active_requests
            active_requests += 1
            max_active_requests = max(max_active_requests, active_requests)
            await real_sleep(0)
            active_requests -= 1
            return None, variants[0], "429", True, None

        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_dir = os.path.join(temp_dir, "legacy")
            cooldown_path = os.path.join(temp_dir, "image_rate_limit.json")
            with open(cooldown_path, "w", encoding="utf-8") as state_file:
                json.dump(
                    {
                        "retry_after_until": time.time() - 1,
                        "consecutive_rate_limits": 1,
                        "max_concurrency": 2,
                    },
                    state_file,
                )
            with patch("scraper.DATA_DIR", temp_dir), patch(
                "scraper.LEGACY_IMAGE_CACHE_DIR", legacy_dir
            ), patch("scraper.IMAGE_DOWNLOAD_BATCH_DELAY_SECONDS", 0), patch(
                "scraper._fetch_image_variants", side_effect=fake_fetch
            ):
                await scraper._download_images(None, groups, "/products/")

            with open(cooldown_path, "r", encoding="utf-8") as state_file:
                cooldown_state = json.load(state_file)

        self.assertEqual(max_active_requests, 2)
        self.assertEqual(cooldown_state["max_concurrency"], 1)
        self.assertGreaterEqual(
            cooldown_state["retry_after_until"],
            time.time() + 599,
        )

    async def test_downloaded_images_persist_and_are_reused(self):
        group = [{"imgs": {"main": "x750-persistent-image.webp"}}]
        fetch = AsyncMock(
            return_value=(
                b"image-bytes" * 60,
                "https://img.chadsflooring.bz/products/x750-persistent-image.webp",
                None,
                False,
                None,
            )
        )
        scraper = RogersRoofingScraper()

        with tempfile.TemporaryDirectory() as temp_dir:
            legacy_dir = os.path.join(temp_dir, "legacy")
            with patch("scraper.DATA_DIR", temp_dir), patch(
                "scraper.LEGACY_IMAGE_CACHE_DIR", legacy_dir
            ), patch("scraper._fetch_image_variants", fetch):
                await scraper._download_images(None, group, "/products/")
                self.assertEqual(
                    len(os.listdir(os.path.join(temp_dir, "cached_images"))), 1
                )
                self.assertFalse(
                    os.path.exists(os.path.join(temp_dir, "image_rate_limit.json"))
                )

                fresh_group = [{"imgs": {"main": "x750-persistent-image.webp"}}]
                await scraper._download_images(None, fresh_group, "/products/")

        fetch.assert_awaited_once()
        self.assertTrue(fresh_group[0]["imgs"]["main"].startswith("__cached__:"))

    async def test_fetch_image_variants_rejects_non_image_then_uses_image(self):
        class Response:
            def __init__(self, content_type, content):
                self.status_code = 200
                self.is_success = True
                self.headers = {"Content-Type": content_type}
                self.content = content

        class FakeClient:
            def __init__(self):
                self.responses = [Response("text/html", b"login page"), Response("image/webp", b"x" * 800)]
                self.requested = []

            async def get(self, image_url):
                self.requested.append(image_url)
                return self.responses.pop(0)

        urls = [
            "https://img.chadsflooring.bz/products/first.webp",
            "https://img.chadsflooring.bz/products/second.webp",
        ]
        client = FakeClient()
        result = await _fetch_image_variants(client, urls)

        self.assertEqual(result[0], b"x" * 800)
        self.assertEqual(result[1], urls[1])
        self.assertEqual(client.requested, urls)

    async def test_fetch_image_variants_uses_largest_available_size(self):
        class Response:
            def __init__(self, status_code, content_type, content):
                self.status_code = status_code
                self.is_success = status_code == 200
                self.headers = {"Content-Type": content_type}
                self.content = content

        responses = [
            Response(404, "text/html", b"not found"),
            Response(200, "image/webp", b"x" * 900),
        ]
        candidate_urls = [
            "https://img.chadsflooring.bz/products/x950-photo.webp",
            "https://img.chadsflooring.bz/products/x750-photo.webp",
            "https://img.chadsflooring.bz/products/x450-photo.webp",
        ]

        class FakeClient:
            def __init__(self):
                self.responses = list(responses)
                self.requested = []

            async def get(self, image_url):
                self.requested.append(image_url)
                return self.responses.pop(0)

        client = FakeClient()
        image_bytes, chosen_url, error, rate_limited, retry_after = await _fetch_image_variants(
            client,
            candidate_urls,
        )

        self.assertEqual(image_bytes, b"x" * 900)
        self.assertEqual(chosen_url, candidate_urls[1])
        self.assertIsNone(error)
        self.assertFalse(rate_limited)
        self.assertIsNone(retry_after)
        self.assertEqual(client.requested, candidate_urls[:2])


if __name__ == "__main__":
    unittest.main()
