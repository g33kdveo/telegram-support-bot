import asyncio
import json
import os
import re
import hashlib
import time
import shutil
import uuid
from urllib.parse import urlparse
from pyppeteer import launch
from pyppeteer.errors import BrowserError, NetworkError
import requests
import httpx
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.getenv("DB_FILE", "bot_database.db")
DATA_DIR = os.path.abspath(
    os.getenv("DATA_DIR") or os.path.dirname(os.path.abspath(DB_FILE))
)
LEGACY_IMAGE_CACHE_DIR = os.path.join(APP_DIR, "cached_images")

_stored_cookies = []
_stored_user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
SCRAPER_INSTANCE_ID = uuid.uuid4().hex[:8]

def get_stored_cookies():
    return _stored_cookies, _stored_user_agent


def _parse_retry_after(value):
    try:
        return max(1.0, float(value))
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(
                1.0,
                (retry_at - datetime.now(timezone.utc)).total_seconds(),
            )
        except (TypeError, ValueError, OverflowError):
            return None


def fetch_authenticated_stock_snapshot(api_key, base_url="https://chadsflooring.bz"):
    cookies, user_agent = get_stored_cookies()
    if not cookies:
        return {"ok": False, "auth_required": True, "error": "No authenticated session"}

    cookie_jar = {
        cookie.get("name"): cookie.get("value")
        for cookie in cookies
        if cookie.get("name")
    }
    headers = {"User-Agent": user_agent}
    if api_key:
        headers["X-Api-Key"] = api_key

    try:
        response = requests.get(
            f"{base_url}/api/products/scrape",
            headers=headers,
            cookies=cookie_jar,
            timeout=30,
        )
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            try:
                retry_after = max(1.0, float(retry_after))
            except (TypeError, ValueError):
                try:
                    retry_at = parsedate_to_datetime(retry_after)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    retry_after = max(1.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    retry_after = RATE_LIMIT_FALLBACK_SECONDS
            return {
                "ok": False,
                "auth_required": False,
                "rate_limited": True,
                "retry_after": retry_after,
                "error": "HTTP 429: Too Many Requests",
            }
        if (
            response.status_code in (401, 403)
            or "login" in response.url.lower()
            or "text/html" in response.headers.get("Content-Type", "").lower()
        ):
            return {"ok": False, "auth_required": True, "error": f"HTTP {response.status_code}"}
        response.raise_for_status()
        payload = response.json()
    except Exception as e:
        return {"ok": False, "auth_required": False, "error": str(e)}
        return {"ok": False, "auth_required": False, "error": "Unexpected API response"}

    snapshot = {}
    group_identity_keys = {}
    duplicate_group_counts = {}
    variant_identity_keys = {}
    duplicate_variant_counts_by_group = {}
    for group in payload["data"]:
        if not isinstance(group, dict):
            continue
        group_base_id = str(
            group.get("id") or group.get("sku") or group.get("slug") or group.get("name")
        )
        group_name = str(group.get("name", group_base_id))
        group_identity = (group_base_id, group_name)
        group_id = group_identity_keys.get(group_identity)
        if group_id is None:
            if group_base_id not in snapshot:
                group_id = group_base_id
            else:
                duplicate_group_counts[group_base_id] = duplicate_group_counts.get(group_base_id, 1) + 1
                group_id = f"{group_base_id}::duplicate:{duplicate_group_counts[group_base_id]}"
            group_identity_keys[group_identity] = group_id

        variants = snapshot.get(group_id, {}).get("variants", {})
        variant_identity_map = variant_identity_keys.setdefault(group_id, {})
        duplicate_variant_counts = duplicate_variant_counts_by_group.setdefault(group_id, {})
        for product in group.get("products", []):
            if not isinstance(product, dict):
                continue
            variant_base_id = str(
                product.get("id") or product.get("sku") or product.get("slug") or product.get("name")
            )
            variant_name = str(product.get("name", variant_base_id))
            variant_identity = (variant_base_id, variant_name)
            variant_id = variant_identity_map.get(variant_identity)
            if variant_id is None:
                if variant_base_id not in variants:
                    variant_id = variant_base_id
                else:
                    duplicate_variant_counts[variant_base_id] = duplicate_variant_counts.get(variant_base_id, 1) + 1
                    variant_id = f"{variant_base_id}::duplicate:{duplicate_variant_counts[variant_base_id]}"
                variant_identity_map[variant_identity] = variant_id
            variants[variant_id] = {
                "name": variant_name,
                "qty": product.get("qty"),
            }

        snapshot[group_id] = {
            "name": group_name,
            "category": str(group.get("cat") or group.get("category") or "Uncategorized"),
            "variants": variants,
        }

    return {
        "ok": True,
        "auth_required": False,
        "snapshot": snapshot,
        "source_group_rows": len(payload["data"]),
        "variant_count": sum(len(group["variants"]) for group in snapshot.values()),
    }

IMAGE_CDN_BASE_URL = "https://img.chadsflooring.bz"
IMAGE_PATH_PREFIX = "/products/"
IMAGE_SIZE = 450
IMAGE_SIZE_VARIANTS = [950, 750, 450, 400, 375, 325, 300, 250, 225, 178, 80]
IMAGE_MIN_SIZE = 300  # Minimum acceptable image size to prevent tiny fallbacks
IMAGE_DOWNLOAD_BATCH_SIZE = 10
IMAGE_DOWNLOAD_CONCURRENCY = 10
IMAGE_DOWNLOAD_BATCH_DELAY_SECONDS = 0.25
IMAGE_FETCH_TIMEOUT = httpx.Timeout(connect=3, read=8, write=10, pool=3)
IMAGE_ALL_FAIL_CHECK_COUNT = 75
RATE_LIMIT_FALLBACK_SECONDS = 300
MAX_IMAGE_RATE_LIMITS_PER_RUN = 3
SCRAPE_BROWSER_MAX_ATTEMPTS = 2


def _image_extension_failsafes(image_url):
    """Same-size filename variants the CDN may store under a different extension form.

    The CDN sometimes serves ``x375-name.jpg.webp`` and sometimes ``x375-name.webp``.
    Toggling that form never changes image quality because the size token is untouched.
    """
    failsafes = []
    match = re.search(r'(?i)\.(jpe?g|png)\.webp$', image_url)
    if match:
        failsafes.append(image_url[:match.start()] + '.webp')
    elif image_url.lower().endswith('.webp'):
        for inner_ext in ('.jpg', '.png'):
            failsafes.append(image_url[:-len('.webp')] + inner_ext + '.webp')
    return failsafes


def _is_retriable_browser_error(error):
    """Return True when Chromium/its connection died and a fresh browser may recover."""
    message = str(error).lower()
    return (
        isinstance(error, (BrowserError, NetworkError))
        or "target closed" in message
        or "connection closed" in message
    )


def _apply_cached_image_references(groups, cached_images):
    for group in groups:
        group_images = group.get('imgs')
        if isinstance(group_images, dict):
            for image_key, image_value in group_images.items():
                if isinstance(image_value, str) and image_value in cached_images:
                    group_images[image_key] = f"__cached__:{cached_images[image_value]}"

        products = group.get('products')
        if not isinstance(products, list):
            continue
        for product in products:
            if not isinstance(product, dict):
                continue
            product_images = product.get('images')
            if isinstance(product_images, list):
                product['images'] = [
                    f"__cached__:{cached_images[image_value]}"
                    if isinstance(image_value, str) and image_value in cached_images
                    else image_value
                    for image_value in product_images
                ]


async def _fetch_image_variants(client, variants, original_url=None):
    failures = []
    failsafe_index = None
    if original_url is not None:
        try:
            failsafe_index = variants.index(original_url)
        except ValueError:
            failsafe_index = None

    consecutive_404s = 0
    i = 0
    while i < len(variants):
        image_url = variants[i]
        try:
            response = await client.get(image_url)
            content_type = response.headers.get("Content-Type", "").lower()
            if response.status_code == 429:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                return None, image_url, f"429 {image_url}", True, retry_after
            if response.is_success and content_type.startswith("image/") and len(response.content) > 500:
                return response.content, image_url, None, False, None
            if response.status_code == 404:
                consecutive_404s += 1
                if (
                    consecutive_404s >= 2
                    and failsafe_index is not None
                    and i < failsafe_index
                ):
                    # Generated size variants clearly do not exist; jump to the failsafe tail.
                    failures.append(f"{response.status_code} {content_type or 'unknown content type'} {image_url}")
                    i = failsafe_index
                    continue
            else:
                consecutive_404s = 0
            failures.append(f"{response.status_code} {content_type or 'unknown content type'} {image_url}")
        except httpx.RequestError as error:
            consecutive_404s = 0
            failures.append(f"{type(error).__name__} {image_url}")
        i += 1
    return None, None, failures[0] if failures else "no usable image variants", False, None

CATEGORIES = [
    "Accessories", "BYOB", "Carts", "Concentrates",
    "Disposables", "Edibles", "Flower", "Merch",
    "Munchies", "Pre-rolls", "Topical"
]


class RogersRoofingScraper:

    def __init__(
        self,
        username=None,
        password=None,
        cookie_string=None,
        api_key=None,
        login_callback=None,
        run_id=None,
        run_label="scrape",
        instance_id=None,
    ):
        self.username = username
        self.password = password
        self.api_key = api_key
        self.login_callback = login_callback
        self.base_url = "https://chadsflooring.bz"
        self.rate_limit_retry_after = 0.0
        self.run_id = run_id or uuid.uuid4().hex[:8]
        self.run_label = run_label
        self.instance_id = instance_id or SCRAPER_INSTANCE_ID
        self._last_browser_crash = False

    def _log(self, message):
        print(
            f"[scrape instance={self.instance_id} pid={os.getpid()} "
            f"source={self.run_label} run={self.run_id}] {message}"
        )

    async def _cleanup_browser(self, browser):
        """Close the browser and kill its process if the connection died first."""
        if not browser:
            return
        try:
            await asyncio.wait_for(browser.close(), timeout=10)
        except Exception:
            pass
        process = getattr(browser, "process", None)
        if process is None:
            return
        try:
            if process.poll() is None:
                self._log("Terminating unresponsive Chromium process after scrape failure")
                process.kill()
        except Exception:
            pass

    async def _await_login_notification(self):
        if not self.login_callback:
            return True
        try:
            notification_future = self.login_callback()
            if notification_future is None:
                return True
            notification_sent = await asyncio.wrap_future(notification_future)
            if notification_sent is False:
                self._log("Login succeeded but admin login DM was not delivered")
                return False
            return True
        except Exception as error:
            self._log(f"Login succeeded but waiting for admin login DM failed: {error}")
            return False

    def _find_chromium(self):
        exec_path = os.getenv("PUPPETEER_EXECUTABLE_PATH")
        if exec_path and os.path.exists(exec_path):
            return exec_path
        candidates = [
            shutil.which("chromium"),
            shutil.which("chromium-browser"),
            shutil.which("google-chrome"),
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
        ]
        for p in candidates:
            if p and os.path.exists(p):
                return p
        nix_store = "/nix/store"
        if os.path.isdir(nix_store):
            for entry in os.listdir(nix_store):
                if "chromium" in entry:
                    candidate = os.path.join(nix_store, entry, "bin", "chromium")
                    if os.path.exists(candidate):
                        return candidate
        return None

    async def _handle_age_gate(self, page):
        try:
            page_content = await page.content()
            page_lower = page_content.lower()
            age_keywords = ['age', 'verify', '21', '18', 'old enough', 'legal age']
            if not any(kw in page_lower for kw in age_keywords):
                return False

            positive_words = ['yes', 'i am 21', 'i am over', 'i am of legal', 'agree', 'confirm', 'enter site']
            negative_words = ['no', 'under', 'not', 'exit', 'leave', 'cancel']

            for sel in ["button", "a.btn", "a.button", "input[type='button']", "input[type='submit']"]:
                elements = await page.querySelectorAll(sel)
                for el in elements:
                    text = await page.evaluate('(el) => (el.innerText || el.value || "").trim()', el)
                    if not text or len(text) > 80:
                        continue
                    text_lower = text.lower()
                    if any(neg in text_lower for neg in negative_words) and not any(pos in text_lower for pos in positive_words):
                        continue
                    if any(pos in text_lower for pos in positive_words):
                        try:
                            await page.evaluate('(el) => el.click()', el)
                        except:
                            try:
                                await el.click()
                            except:
                                continue
                        await asyncio.sleep(3)
                        return True

            for xpath in [
                "//button[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'yes')]",
                "//a[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'yes')]",
            ]:
                try:
                    els = await page.xpath(xpath)
                    for el in els:
                        text = await page.evaluate('(el) => (el.innerText || "").trim()', el)
                        if any(neg in text.lower() for neg in negative_words):
                            continue
                        await page.evaluate('(el) => el.click()', el)
                        await asyncio.sleep(3)
                        return True
                except:
                    pass
            return False
        except Exception as e:
            print(f"Age gate error: {e}")
            return False

    async def _login(self, page):
        if not self.username or not self.password:
            print("No credentials provided, skipping login.")
            return False

        self._log("Navigating to login page")
        for attempt in range(3):
            try:
                await page.goto(f"{self.base_url}/login", {'waitUntil': 'domcontentloaded', 'timeout': 120000})
                break
            except Exception as e:
                print(f"  Login nav attempt {attempt+1} failed: {e}")
                if attempt == 2:
                    raise
                await asyncio.sleep(5)
        await asyncio.sleep(3)

        await self._handle_age_gate(page)

        try:
            await page.waitForSelector("input[type='password']", {'timeout': 10000})
        except:
            await asyncio.sleep(2)

        email_filled = False
        for sel in ["input[name='email']", "input[type='email']", "input[name='username']", "input[type='text']"]:
            try:
                el = await page.querySelector(sel)
                if el:
                    await page.evaluate('(el) => { el.value = ""; }', el)
                    await el.click()
                    await asyncio.sleep(0.3)
                    await page.type(sel, self.username, {'delay': 50})
                    email_filled = True
                    self._log(f"Filled username using: {sel}")
                    break
            except:
                pass

        if not email_filled:
            print("WARNING: Could not find email/username input!")

        try:
            pwd_el = await page.querySelector("input[type='password']")
            if pwd_el:
                await pwd_el.click()
                await asyncio.sleep(0.3)
                await page.type("input[type='password']", self.password, {'delay': 50})
        except Exception as e:
            print(f"Password fill error: {e}")

        await asyncio.sleep(1)

        login_submitted = False
        for sel in ["button[type='submit']", "input[type='submit']", "button.login-btn", "button.btn-primary"]:
            try:
                btn = await page.querySelector(sel)
                if btn:
                    await btn.click()
                    login_submitted = True
                    break
            except:
                pass

        if not login_submitted:
            try:
                btns = await page.querySelectorAll("button")
                for btn in btns:
                    text = await page.evaluate('(el) => el.innerText || ""', btn)
                    if any(w in text.lower() for w in ['log in', 'login', 'sign in', 'submit']):
                        await btn.click()
                        login_submitted = True
                        break
            except:
                pass

        if not login_submitted:
            await page.keyboard.press('Enter')

        try:
            await page.waitForNavigation({'waitUntil': 'networkidle2', 'timeout': 30000})
        except:
            pass

        await asyncio.sleep(2)
        current_url = page.url
        if 'login' not in current_url.lower():
            self._log("Login successful")
            global _stored_cookies, _stored_user_agent
            try:
                _stored_cookies = await page.cookies()
                ua = await page.evaluate('() => navigator.userAgent')
                if ua:
                    _stored_user_agent = ua
                self._log(f"Stored {len(_stored_cookies)} cookies for image proxy")
            except Exception as ce:
                print(f"  Warning: Could not extract cookies: {ce}")
            await self._await_login_notification()
            return True
        else:
            self._log("WARNING: May still be on login page; continuing anyway")
            return False

    async def _fetch_scrape_endpoint(self, page):
        url = f"{self.base_url}/api/products/scrape"
        self._log(f"Fetching scrape endpoint: {url}")

        for attempt in range(3):
            try:
                json_text = await page.evaluate('''(url, apiKey) => {
                    const headers = {};
                    if (apiKey) {
                        headers['X-Api-Key'] = apiKey;
                    }
                    return fetch(url, {
                        credentials: 'include',
                        headers: headers
                    })
                        .then(r => {
                            if (r.status === 429) {
                                const retryHeader = r.headers.get('Retry-After');
                                let retryAfter = 300;
                                if (retryHeader) {
                                    const seconds = Number(retryHeader);
                                    if (Number.isFinite(seconds) && seconds > 0) {
                                        retryAfter = seconds;
                                    } else {
                                        const retryAt = Date.parse(retryHeader);
                                        if (Number.isFinite(retryAt)) {
                                            retryAfter = Math.max(1, (retryAt - Date.now()) / 1000);
                                        }
                                    }
                                }
                                return JSON.stringify({_error: 'HTTP 429', retry_after: retryAfter});
                            }
                            if (!r.ok) return JSON.stringify({_error: 'HTTP ' + r.status});
                            return r.text();
                        })
                        .catch(e => JSON.stringify({_error: e.message}));
                }''', url, self.api_key)

                if not json_text:
                    print(f"  Attempt {attempt+1}: Empty response")
                    await asyncio.sleep(3)
                    continue

                data = json.loads(json_text)
                if isinstance(data, dict) and data.get('_error'):
                    if data["_error"] == "HTTP 429":
                        try:
                            self.rate_limit_retry_after = max(
                                1.0,
                                float(data.get("retry_after") or RATE_LIMIT_FALLBACK_SECONDS),
                            )
                        except (TypeError, ValueError):
                            self.rate_limit_retry_after = RATE_LIMIT_FALLBACK_SECONDS
                        self._log(
                            f"API rate limited; retry after {self.rate_limit_retry_after:.0f}s "
                            "(not retrying immediately)"
                        )
                        return None
                    print(f"  Attempt {attempt+1}: API error: {data['_error']}")
                    await asyncio.sleep(3)
                    continue

                if isinstance(data, dict) and isinstance(data.get('data'), list):
                    print(f"  Success: {len(data['data'])} product groups")
                    return data

                print(f"  Attempt {attempt+1}: Unexpected format, keys: {list(data.keys()) if isinstance(data, dict) else type(data)}")
                await asyncio.sleep(3)

            except Exception as e:
                print(f"  Attempt {attempt+1} error: {e}")
                await asyncio.sleep(3)

        return None

    def _resolve_image_url(self, img_val, img_prefix, size=None):
        """Resolve a single image URL, optionally with a specific size."""
        if not isinstance(img_val, str) or not img_val:
            return None

        resolved = img_val.strip()
        size_val = size if size is not None else IMAGE_SIZE

        if 'x_imgvariantsize' in resolved.lower():
            resolved = re.sub(r'x_imgvariantsize', f'x{size_val}', resolved, flags=re.IGNORECASE)
        elif size is not None:
            if re.search(r'(?i)(^|/)x\d+-', resolved):
                resolved = re.sub(
                    r'(^|/)x\d+-',
                    lambda match: f"{match.group(1)}x{size_val}-",
                    resolved,
                    count=1,
                    flags=re.IGNORECASE,
                )
            else:
                # The source filename has no size token; prepend one before the filename
                # so the CDN's resized derivatives can still be found.
                slash = resolved.rfind('/')
                resolved = f"{resolved[:slash + 1]}x{size_val}-{resolved[slash + 1:]}"
        # When size is None, preserve the original URL unchanged.

        if resolved.startswith(('http://', 'https://')):
            parsed = urlparse(resolved)
            if parsed.hostname == 'img.chadsflooring.bz':
                return resolved
            if parsed.hostname in {'chadsflooring.bz', 'www.chadsflooring.bz'}:
                resolved = parsed.path
            else:
                return resolved

        normalized_path = resolved.lstrip('/')
        if normalized_path.startswith('uploads/products/'):
            normalized_path = normalized_path[len('uploads/'):]
        elif not normalized_path.startswith('products/'):
            prefix = (img_prefix or IMAGE_PATH_PREFIX).strip('/')
            if prefix.startswith('uploads/products/'):
                prefix = 'products'
            elif prefix != 'products':
                prefix = 'products'
            normalized_path = f"{prefix}/{normalized_path}"

        return f"{IMAGE_CDN_BASE_URL}/{normalized_path}"
    
    def _get_image_url_variants(self, img_val, img_prefix):
        """Ordered URL candidates: quality-first, with original-name and extension failsafes."""
        if not isinstance(img_val, str) or not img_val:
            return []

        original_url = self._resolve_image_url(img_val, img_prefix, size=None)
        has_size_token = bool(re.search(r'(?i)(?:^|/)x\d+-', img_val.strip()))

        variants = []
        if has_size_token:
            # The source names a concrete file size; the CDN usually generates larger
            # derivatives, so try high quality first and keep the original as fallback.
            for size in IMAGE_SIZE_VARIANTS:
                if size >= IMAGE_MIN_SIZE:
                    url = self._resolve_image_url(img_val, img_prefix, size)
                    if url:
                        variants.append(url)
            if original_url:
                variants.append(original_url)
        else:
            # No size token: the source URL is authoritative, so try it first, then
            # guess high-quality size variants in case the CDN only stores resized files.
            if original_url:
                variants.append(original_url)
            for size in IMAGE_SIZE_VARIANTS:
                if size >= IMAGE_MIN_SIZE:
                    url = self._resolve_image_url(img_val, img_prefix, size)
                    if url:
                        variants.append(url)

        if original_url:
            variants.extend(_image_extension_failsafes(original_url))
        return list(dict.fromkeys(variants))

    async def _download_images(self, page, groups, img_prefix):
        img_cache_dir = os.path.join(DATA_DIR, "cached_images")
        cache_dirs = [img_cache_dir]
        if os.path.abspath(LEGACY_IMAGE_CACHE_DIR) != os.path.abspath(img_cache_dir):
            cache_dirs.append(LEGACY_IMAGE_CACHE_DIR)
        os.makedirs(img_cache_dir, exist_ok=True)

        def find_cached_image(cache_fname):
            for cache_dir in cache_dirs:
                cache_path = os.path.join(cache_dir, cache_fname)
                if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 500:
                    return cache_path
            return None

        print(f"\n--- DOWNLOADING IMAGES ---")

        # Build URL variant mapping (template -> list of variants from largest to smallest)
        url_variants_map = {}
        
        for g in groups:
            imgs = g.get('imgs')
            if isinstance(imgs, dict):
                for ikey, ival in imgs.items():
                    if isinstance(ival, str) and ival and ival not in url_variants_map:
                        variants = self._get_image_url_variants(ival, img_prefix)
                        if variants:
                            url_variants_map[ival] = variants

            for p in g.get('products', []):
                if not isinstance(p, dict):
                    continue
                for img_val in p.get('images', []):
                    if isinstance(img_val, str) and img_val and img_val not in url_variants_map:
                        variants = self._get_image_url_variants(img_val, img_prefix)
                        if variants:
                            url_variants_map[img_val] = variants

        # Build cache mapping using template key
        url_map = {}
        for img_template, variants in url_variants_map.items():
            if variants:
                ext = 'webp'
                if '.' in img_template:
                    raw_ext = img_template.rsplit('.', 1)[-1].lower()
                    if raw_ext in ('webp', 'png', 'jpg', 'jpeg', 'gif'):
                        ext = raw_ext
                # Use template as cache key so all sizes of same image use same cache file
                url_hash = hashlib.md5(img_template.encode()).hexdigest()[:16]
                cache_fname = f"{url_hash}.{ext}"
                url_map[img_template] = (variants, cache_fname, ext)

        print(f"  Unique images: {len(url_map)}")

        items = []
        cached_before = 0
        for img_template, cache_entry in url_map.items():
            cache_fname = cache_entry[1]
            if find_cached_image(cache_fname):
                cached_before += 1
            else:
                items.append((img_template, cache_entry))
        print(f"  Reusing {cached_before} cached images; downloading {len(items)}")

        if items:
            cookies, user_agent = get_stored_cookies()
            downloaded = 0
            failed = 0
            total = len(items)
            start_time = time.time()
            paused_seconds = 0.0
            rate_limited = False
            consecutive_rate_limits = 0
            rate_limit_events = 0
            download_concurrency = IMAGE_DOWNLOAD_CONCURRENCY
            first_failure = None

            headers = {
                "User-Agent": user_agent,
                "Referer": self.base_url.rstrip("/") + "/",
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            }
            cookie_jar = httpx.Cookies()
            for cookie in cookies:
                cookie_name = cookie.get("name")
                if cookie_name:
                    cookie_jar.set(
                        cookie_name,
                        cookie.get("value", ""),
                        domain=cookie.get("domain") or urlparse(self.base_url).hostname,
                        path=cookie.get("path") or "/",
                    )

            cooldown_path = os.path.join(DATA_DIR, "image_rate_limit.json")
            try:
                with open(cooldown_path, "r", encoding="utf-8") as state_file:
                    cooldown_state = json.load(state_file)
                cooldown_until = float(cooldown_state.get("retry_after_until", 0))
                consecutive_rate_limits = max(
                    0, int(cooldown_state.get("consecutive_rate_limits", 0))
                )
                download_concurrency = max(
                    1,
                    min(
                        IMAGE_DOWNLOAD_CONCURRENCY,
                        int(cooldown_state.get("max_concurrency", IMAGE_DOWNLOAD_CONCURRENCY)),
                    ),
                )
            except FileNotFoundError:
                cooldown_until = 0
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
                print(f"⚠️ Could not load image rate-limit state: {error}")
                cooldown_until = 0
                consecutive_rate_limits = 0
                download_concurrency = IMAGE_DOWNLOAD_CONCURRENCY

            cooldown_remaining = cooldown_until - time.time()
            if cooldown_remaining > 0:
                print(
                    f"  Image source cooldown active for {cooldown_remaining:.0f}s; "
                    "waiting before resuming uncached images."
                )
                await asyncio.sleep(cooldown_remaining)
                paused_seconds += cooldown_remaining
            else:
                consecutive_rate_limits = 0

            semaphore = asyncio.Semaphore(download_concurrency)
            if not rate_limited:
                async with httpx.AsyncClient(
                    headers=headers,
                    cookies=cookie_jar,
                    timeout=IMAGE_FETCH_TIMEOUT,
                    follow_redirects=True,
                ) as client:
                    for i in range(0, total, IMAGE_DOWNLOAD_BATCH_SIZE):
                        batch = items[i:i + IMAGE_DOWNLOAD_BATCH_SIZE]
                        batch_retry_after = None

                        async def fetch_one(variants, original_url):
                            async with semaphore:
                                return await _fetch_image_variants(
                                    client,
                                    variants,
                                    original_url=original_url,
                                )

                        results = await asyncio.gather(
                            *(
                                fetch_one(
                                    variants,
                                    self._resolve_image_url(img_template, img_prefix, size=None),
                                )
                                for img_template, (variants, _, _) in batch
                            ),
                            return_exceptions=True,
                        )

                        for (img_template, (_, cache_fname, _)), result in zip(batch, results):
                            if isinstance(result, Exception):
                                image_bytes, used_url, error, is_rate_limited, retry_after = (
                                    None,
                                    None,
                                    f"{type(result).__name__}: {result}",
                                    False,
                                    None,
                                )
                            else:
                                image_bytes, used_url, error, is_rate_limited, retry_after = result

                            if image_bytes:
                                with open(os.path.join(img_cache_dir, cache_fname), 'wb') as imgf:
                                    imgf.write(image_bytes)
                                downloaded += 1
                            else:
                                failed += 1
                                if first_failure is None and error:
                                    first_failure = error
                                if is_rate_limited:
                                    rate_limited = True
                                    if retry_after is not None:
                                        batch_retry_after = max(
                                            batch_retry_after or 0, retry_after
                                        )

                        processed = min(i + len(batch), total)
                        elapsed = max(
                            0.001,
                            time.time() - start_time - paused_seconds,
                        )
                        rate = processed / elapsed if elapsed > 0 else 0
                        remaining = (total - processed) / rate if rate > 0 else 0
                        print(
                            f"  Progress: {processed}/{total} ({downloaded} ok, {failed} fail) "
                            f"~{remaining:.0f}s remaining"
                        )
                        if first_failure:
                            print(f"  First image request failure: {first_failure}")
                        if rate_limited:
                            rate_limit_events += 1
                            consecutive_rate_limits += 1
                            download_concurrency = max(1, download_concurrency // 2)
                            semaphore = asyncio.Semaphore(download_concurrency)
                            fallback_delay = min(
                                RATE_LIMIT_FALLBACK_SECONDS
                                * (2 ** (consecutive_rate_limits - 1)),
                                1800,
                            )
                            retry_delay = max(batch_retry_after or 0, fallback_delay)
                            try:
                                os.makedirs(DATA_DIR, exist_ok=True)
                                with open(cooldown_path, "w", encoding="utf-8") as state_file:
                                    json.dump(
                                        {
                                            "retry_after_until": time.time() + retry_delay,
                                            "consecutive_rate_limits": consecutive_rate_limits,
                                            "max_concurrency": download_concurrency,
                                        },
                                        state_file,
                                    )
                            except OSError as error:
                                print(f"⚠️ Could not save image rate-limit state: {error}")
                            if rate_limit_events >= MAX_IMAGE_RATE_LIMITS_PER_RUN:
                                print(
                                    f"  Repeated image rate limits; saved a {retry_delay:.0f}s "
                                    "cooldown and ending this image pass."
                                )
                                break
                            print(
                                f"  Image source returned HTTP 429; pausing requests for "
                                f"{retry_delay:.0f}s and reducing concurrency to "
                                f"{download_concurrency}."
                            )
                            if processed >= total:
                                break
                            await asyncio.sleep(retry_delay)
                            paused_seconds += retry_delay
                            rate_limited = False
                            continue
                        consecutive_rate_limits = 0
                        if downloaded == 0 and processed >= IMAGE_ALL_FAIL_CHECK_COUNT:
                            print(
                                f"  No images succeeded in the first {processed}; "
                                "stopping image requests to avoid a catalog-wide retry storm."
                            )
                            break
                        if processed < total:
                            await asyncio.sleep(IMAGE_DOWNLOAD_BATCH_DELAY_SECONDS)

            if not rate_limited:
                try:
                    os.remove(cooldown_path)
                except FileNotFoundError:
                    pass
                except OSError as error:
                    print(f"⚠️ Could not clear image rate-limit state: {error}")

            self._log(
                f"Image downloads finished: {downloaded} downloaded, {failed} failed, "
                f"{time.time() - start_time:.1f}s"
            )
        elif not url_map:
            print("  No images to download")
        else:
            print("  All detected images are already cached")

        cached_images = {}
        for img_template, (_, cache_fname, _) in url_map.items():
            if find_cached_image(cache_fname):
                cached_images[img_template] = cache_fname

        _apply_cached_image_references(groups, cached_images)

        cached_count = len(os.listdir(img_cache_dir)) if os.path.exists(img_cache_dir) else 0
        print(f"  Total cached images on disk: {cached_count}")

        # Return url_map with primary URL for UI (will use highest available from cache)
        result_map = {}
        for img_template, (variants, cache_fname, ext) in url_map.items():
            if img_template in cached_images:
                result_map[img_template] = (variants[0], cache_fname)
        return result_map

    async def _scrape_async(self, download_images=True):
        for attempt in range(1, SCRAPE_BROWSER_MAX_ATTEMPTS + 1):
            self._last_browser_crash = False
            result = await self._scrape_once(download_images)
            if result.get("data") or result.get("rate_limited"):
                return result
            if self._last_browser_crash and attempt < SCRAPE_BROWSER_MAX_ATTEMPTS:
                self._log(
                    f"Browser crashed during scrape attempt {attempt}/{SCRAPE_BROWSER_MAX_ATTEMPTS}; "
                    "retrying with a fresh browser"
                )
                await asyncio.sleep(5)
                continue
            return result
        return {"data": [], "imagePathPrefix": IMAGE_PATH_PREFIX}

    async def _scrape_once(self, download_images=True):
        print("=" * 60)
        self._log("Starting catalog scrape")
        print("=" * 60)

        browser = None

        try:
            exec_path = self._find_chromium()
            if not exec_path:
                print("ERROR: No chromium binary found.")
                return {"data": []}

            print(f"Using browser: {exec_path}")
            browser = await launch(
                headless=True,
                executablePath=exec_path,
                args=[
                    '--no-sandbox', '--disable-setuid-sandbox',
                    '--disable-dev-shm-usage', '--disable-gpu',
                    '--disable-extensions', '--no-first-run',
                    '--disable-background-networking', '--disable-default-apps',
                    '--disable-sync', '--disable-translate',
                    '--hide-scrollbars', '--mute-audio',
                    '--js-flags=--max-old-space-size=256',
                ],
                autoClose=False,
                handleSIGINT=False, handleSIGTERM=False, handleSIGHUP=False,
                dumpio=False,
            )
            page = await browser.newPage()
            await page.setUserAgent(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            )
            await page.setViewport({'width': 1280, 'height': 800})

            self._log("Navigating to site")
            for attempt in range(3):
                try:
                    await page.goto(self.base_url, {'waitUntil': 'domcontentloaded', 'timeout': 120000})
                    break
                except Exception as e:
                    print(f"  Nav attempt {attempt+1} failed: {e}")
                    if attempt == 2:
                        raise
                    await asyncio.sleep(5)
            await asyncio.sleep(3)

            content = await page.content()
            if "performing updates" in content.lower() or "maintenance" in content.lower():
                raise Exception("Site Under Maintenance")

            self._log("Checking age verification")
            age_handled = await self._handle_age_gate(page)
            if age_handled:
                print("Age verification completed.")

            login_successful = await self._login(page)

            scrape_data = await self._fetch_scrape_endpoint(page)
            if not scrape_data or not isinstance(scrape_data.get('data'), list):
                print("ERROR: Failed to fetch scrape endpoint")
                return {
                    "data": [],
                    "rate_limited": self.rate_limit_retry_after > 0,
                    "retry_after": self.rate_limit_retry_after,
                }

            all_groups = scrape_data['data']
            source_img_prefix = str(scrape_data.get('imagePathPrefix') or '').strip()
            img_prefix = IMAGE_PATH_PREFIX
            if not img_prefix.endswith('/'):
                img_prefix += '/'
            if source_img_prefix and img_prefix != source_img_prefix:
                print(
                    f"  Normalized image prefix {source_img_prefix!r} "
                    f"to {img_prefix!r}"
                )

            total_variants = sum(len(g.get('products', [])) for g in all_groups)
            has_imgs = sum(1 for g in all_groups if g.get('imgs') and isinstance(g['imgs'], dict) and len(g['imgs']) > 0)
            total_stock = 0
            for g in all_groups:
                for p in g.get('products', []):
                    if isinstance(p, dict):
                        qty = p.get('qty', 0)
                        if isinstance(qty, (int, float)):
                            total_stock += int(qty)
                        elif isinstance(qty, str):
                            try:
                                total_stock += int(qty.replace('+', '').strip() or '0')
                            except:
                                pass

            cats_summary = {}
            for g in all_groups:
                cat = g.get('cat') or 'Uncategorized'
                cats_summary[cat] = cats_summary.get(cat, 0) + 1
            brands_summary = {}
            for g in all_groups:
                brand = g.get('brand') or 'Unknown'
                brands_summary[brand] = brands_summary.get(brand, 0) + 1

            print(f"\n{'='*60}")
            print(f"SCRAPE RESULTS:")
            print(f"  Groups: {len(all_groups)}")
            print(f"  Variants: {total_variants}")
            print(f"  Images: {has_imgs}/{len(all_groups)} groups have images")
            print(f"  Stock: {total_stock} total qty")
            print(f"\n  Categories:")
            for c, count in sorted(cats_summary.items(), key=lambda x: -x[1]):
                print(f"    {c}: {count}")
            print(f"\n  Top brands:")
            for b, count in sorted(brands_summary.items(), key=lambda x: -x[1])[:15]:
                print(f"    {b}: {count}")
            print(f"{'='*60}")

            if download_images:
                print("\n--- PRESERVING SOURCE IMAGE SIZES ---")
                print("  Concrete image sizes are kept as-is; only placeholder URLs get size variants.")
                try:
                    await self._download_images(page, all_groups, img_prefix)
                except Exception as e:
                    self._log(f"Image download aborted safely: {e}")

            await self._cleanup_browser(browser)
            browser = None

            return {
                "data": all_groups,
                "imagePathPrefix": img_prefix,
                "imageSizeVariants": scrape_data.get('imageSizeVariants', IMAGE_SIZE_VARIANTS),
                "lastUpdated": scrape_data.get('lastUpdated'),
                "nextUpdate": scrape_data.get('nextUpdate'),
                "login_successful": login_successful,
            }

        except Exception as e:
            self._last_browser_crash = _is_retriable_browser_error(e)
            self._log(f"Scraper failed: {e}")
            import traceback
            traceback.print_exc()
        finally:
            await self._cleanup_browser(browser)

        return {"data": [], "imagePathPrefix": IMAGE_PATH_PREFIX}

    def get_products(self):
        loop = None
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            return loop.run_until_complete(self._scrape_async())
        except Exception as e:
            self._log(f"Scraper wrapper failed: {e}")
            import traceback
            traceback.print_exc()
            return {"data": [], "error": True}
        finally:
            if loop:
                try:
                    loop.close()
                except:
                    pass

    def get_stock_snapshot(self):
        loop = None
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            return loop.run_until_complete(self._scrape_async(download_images=False))
        except Exception as e:
            print(f"Stock Snapshot Wrapper Error: {e}")
            import traceback
            traceback.print_exc()
            return {"data": [], "error": True}
        finally:
            if loop:
                try:
                    loop.close()
                except:
                    pass


if __name__ == "__main__":
    print("Running local scraper test...")
    scraper = RogersRoofingScraper(
        username=os.getenv("CHADS_USERNAME"),
        password=os.getenv("CHADS_PASSWORD")
    )
    result = scraper.get_products()
    count = len(result.get('data', []))
    print(f"Test Complete! Found {count} products.")
    with open("scraped_products_test.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print("Saved results to scraped_products_test.json")