"""
AfroGlamour Cosmetics scraper
- Saves: afroglamour_products.csv, afroglamour_products.xlsx
         afroglamour_ingredients_grouped.csv, afroglamour_ingredients_grouped.xlsx
- Usage:
    python afroglamour_scraper.py --output-dir ./out --max-products 150
    python afroglamour_scraper.py --selenium   # use Selenium (if required)
Notes:
- The script first checks robots.txt. If crawling /shop/ or /product/ is disallowed, it will stop.
- Use responsibly and respect site terms. Don't run heavy scraping during site peak hours.
"""

import argparse
import time
import re
import os
import sys
import json
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
import pandas as pd
from collections import Counter, defaultdict
from pathlib import Path
from random import uniform

# Optional: selenium for JS-rendered pages
USE_SELENIUM = False
try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options as ChromeOptions
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    SELENIUM_AVAILABLE = True
except Exception:
    SELENIUM_AVAILABLE = False

DEFAULT_USER_AGENT = "AfroGlamourScraper/1.0 (+https://example.com) PythonRequests"

# ---------- Utility functions ----------
def polite_sleep(min_s=0.8, max_s=1.8):
    time.sleep(uniform(min_s, max_s))

def check_robots_txt(base_url, user_agent=DEFAULT_USER_AGENT):
    """
    Returns True if crawling shop/product paths is allowed for this user-agent.
    Very conservative: fetches /robots.txt and checks Disallow lines for User-agent: * and for our UA.
    """
    robots_url = urljoin(base_url, "/robots.txt")
    try:
        r = requests.get(robots_url, timeout=10, headers={"User-Agent": user_agent})
        if r.status_code != 200:
            # No robots.txt or unreachable -> behave politely but allow by default
            return True, None
        content = r.text
    except Exception as e:
        return True, None

    # Very small robots parser (not fully RFC compliant)
    ua_sections = []
    current_ua = None
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if line.lower().startswith('user-agent:'):
            current_ua = line.split(':', 1)[1].strip()
            ua_sections.append((current_ua, []))
        elif line.lower().startswith('disallow:') and current_ua is not None:
            path = line.split(':', 1)[1].strip()
            ua_sections[-1][1].append(path)

    # Find disallows for exact UA first, then '*' if present
    disallows = []
    for ua, paths in ua_sections:
        if ua == '*' or ua.lower() in user_agent.lower():
            disallows.extend(paths)

    # If any disallow is '/', block
    is_allowed = True
    blocking_paths = []
    for d in disallows:
        if d == '/':
            is_allowed = False
            blocking_paths.append(d)
        # if robots disallow shop or product directories
        if d and ('/shop' in d or '/product' in d or '/cart' in d or '/checkout' in d):
            # conservative: treat these as blocking for our needs
            blocking_paths.append(d)
    if blocking_paths:
        return False, blocking_paths
    return is_allowed, blocking_paths

def fetch_url(session, url, selenium_driver=None, timeout=20, use_selenium=False):
    """
    Fetch page HTML. If use_selenium True and selenium_driver provided, render with selenium.
    """
    if use_selenium and selenium_driver:
        selenium_driver.get(url)
        # wait a short while for dynamic content -- adjust as needed
        time.sleep(1.2)
        return selenium_driver.page_source
    else:
        headers = {"User-Agent": DEFAULT_USER_AGENT}
        r = session.get(url, timeout=timeout, headers=headers)
        r.raise_for_status()
        return r.text

def absolute_url(base, link):
    if not link:
        return ''
    return urljoin(base, link)

# ---------- Extraction heuristics ----------
def extract_text_from(el):
    return el.get_text(separator=' ', strip=True) if el else ''

def extract_price_from_soup(soup):
    # Common selectors for price
    selectors = ['.woocommerce-Price-amount', '.price', '.product-price', '.amount']
    for sel in selectors:
        el = soup.select_one(sel)
        if el:
            return el.get_text(' ', strip=True)
    # fallback: search for currency patterns like AED 30.00, $12.99
    txt = soup.get_text(' ', strip=True)
    m = re.search(r'([A-Z]{2,3}\s*)?₹?\$?\£?\€?\d{1,3}(?:[,\d{3}]*)(?:\.\d{1,2})?', txt)
    return m.group(0) if m else ''

def extract_images_from_soup(soup, base_url):
    imgs = []
    for img in soup.select('img'):
        for attr in ('data-lazy-src', 'data-lazy', 'data-src', 'srcset', 'src'):
            val = img.get(attr)
            if not val:
                continue
            # for srcset, get all http urls
            urls = re.findall(r'https?://[^,"\s\)]+', val)
            if not urls:
                # maybe relative path
                urls = [urljoin(base_url, val)]
            for u in urls:
                if u not in imgs:
                    imgs.append(u)
            if imgs:
                break
    return imgs

def infer_size_volume(text):
    m = re.search(r'(\d+\s?(?:ml|mL|ML|g|gm|gram|grams|kg|oz|fl oz|mls|mg))', text, re.IGNORECASE)
    return m.group(1) if m else ''

def extract_ingredients_from_text(text):
    # Look for "Ingredients" label
    m = re.search(r'Ingredients[:\s\-]*([^\n\r]+(?:[\n\r].+)?)', text, re.IGNORECASE)
    if m:
        s = m.group(1).strip()
        # stop at next common heading
        s = re.split(r'(?:Directions|How to use|Usage|Benefits|Description|Skin Concern)[:\-\n]', s, flags=re.IGNORECASE)[0]
        return re.sub(r'\s+', ' ', s).strip()
    return ''

def infer_skin_concern(text):
    t = text.lower()
    tags = []
    mapping = {
        'Hyperpigmentation / Brightening': ['whiten','whitening','brighten','lighten','glutathione','spot','dark spot','pigment'],
        'Dryness / Hydration': ['moistur','hydr','dry skin','nourish','glycerin','hyaluronic'],
        'Acne / Blemishes': ['acne','pimple','blemish','salicylic','benzoyl','anti-acne'],
        'Aging / Wrinkles': ['anti-age','anti aging','wrinkl','collagen','retinol'],
        'Sensitivity / Redness': ['sensitive','sooth','calm','aloe','fragrance-free'],
        'Sun protection': ['spf','sun','uv','sunscreen','uva','uvb']
    }
    for label, keys in mapping.items():
        for k in keys:
            if k in t:
                tags.append(label)
                break
    return '; '.join(tags) if tags else 'General / Unknown'

def clean_whitespace(s):
    return re.sub(r'\s+', ' ', (s or '')).strip()

# ---------- Product page parser ----------
def parse_product_page(html, url):
    soup = BeautifulSoup(html, 'html.parser')
    data = {}
    data['Source URL'] = url
    data['Product Name'] = clean_whitespace(
        extract_text_from(soup.select_one('.product_title') or soup.select_one('.woocommerce-loop-product__title') or soup.select_one('h1.entry-title') ) )
    # product id / sku
    prod_id = None
    # try data-product_id
    el = soup.select_one('[data-product_id]')
    if el:
        prod_id = el.get('data-product_id')
    if not prod_id:
        # try class post-1234
        classes = ' '.join(soup.get('class') or []) if isinstance(soup.get('class'), list) else ''
        m = re.search(r'post-(\d+)', str(soup))
        if m:
            prod_id = m.group(1)
    data['Product ID'] = prod_id or ''
    # brand
    brand = ''
    bd = soup.select_one('.brand, .product-brand, .posted_in a')
    if bd:
        brand = extract_text_from(bd)
    else:
        # try meta
        m = re.search(r'Brand[:\s]*([A-Za-z0-9 &\-]+)', soup.get_text(' ', strip=True))
        if m:
            brand = m.group(1)
    data['Brand Name'] = brand
    # product line / categories
    cats = [a.get_text(strip=True) for a in soup.select('.posted_in a, .product_meta a, .product-categories a') if a.get_text(strip=True)]
    data['Product Line Name'] = '; '.join(sorted(set(cats)))
    # description
    desc = ''
    for sel in ['#tab-description', '.woocommerce-Tabs-panel--description', '.product-short-description', '.entry-content', '.description']:
        el = soup.select_one(sel)
        if el:
            desc = extract_text_from(el)
            break
    # fallback: meta content
    if not desc:
        meta = soup.find('meta', {'name': 'description'})
        if meta and meta.get('content'):
            desc = meta.get('content')
    data['Product Description'] = clean_whitespace(desc)
    # images
    imgs = extract_images_from_soup(soup, url)
    data['Product Images'] = '; '.join(imgs)
    # barcode (EAN/UPC)
    bc = re.search(r'(?:Barcode|EAN|UPC)[:\s]*([A-Z0-9\-]+)', soup.get_text(' ', strip=True), re.IGNORECASE)
    data['Barcode'] = bc.group(1) if bc else ''
    # price
    data['Price'] = extract_price_from_soup(soup)
    # size/volume
    data['Size/Volume'] = infer_size_volume((data['Product Name'] or '') + ' ' + data['Product Description'])
    # ingredients
    ingredients = extract_ingredients_from_text(soup.get_text(' ', strip=True))
    data['Ingredients'] = clean_whitespace(ingredients)
    # sku (if present)
    sku_el = soup.select_one('.sku, .product_meta .sku')
    data['SKU'] = extract_text_from(sku_el).replace('SKU:', '').strip() if sku_el else ''
    # inferred skin concern
    data['Skin Concern (inferred)'] = infer_skin_concern((data['Product Description'] or '') + ' ' + (data['Product Name'] or ''))
    return data

# ---------- Discovery (product links) ----------
def discover_product_links(session, base_url, max_pages=300, max_links=1000):
    """
    Discover product links via:
     - sitemap (/sitemap or /sitemap.xml)
     - /shop/page/N pagination
     - product tag/category listing pages
    Returns a deduplicated list of absolute product page URLs.
    """
    found = []
    # try sitemap page
    sitemap_urls = []
    try:
        r = session.get(urljoin(base_url, "/sitemap/"), headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=10)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, 'html.parser')
            for a in soup.select('a'):
                href = a.get('href') or a.get('data-href')
                if href and '/product' in href or '/shop' in href or '/product-' in href or '/product/' in href:
                    sitemap_urls.append(href)
    except Exception:
        pass

    # Try shop pagination
    # we'll iterate pages until we stop finding new product links or reach max_pages
    page = 1
    consecutive_empty = 0
    while page <= max_pages and len(found) < max_links:
        shop_page = urljoin(base_url, f'/shop/page/{page}/')
        try:
            r = session.get(shop_page, headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=12)
            if r.status_code != 200:
                break
            soup = BeautifulSoup(r.text, 'html.parser')
            # product anchors often have href containing '/product/' or product slug
            anchors = soup.select('a.woocommerce-LoopProduct-link, a[href*="/product/"], a[href*="/product-"] , a.product_link, .product a')
            new_on_page = 0
            for a in anchors:
                href = a.get('href')
                if not href:
                    continue
                href_abs = urljoin(base_url, href)
                # basic filter: only same domain
                if urlparse(href_abs).netloc != urlparse(base_url).netloc:
                    continue
                if href_abs not in found:
                    found.append(href_abs)
                    new_on_page += 1
            if new_on_page == 0:
                consecutive_empty += 1
                if consecutive_empty >= 3:
                    break
            else:
                consecutive_empty = 0
        except Exception:
            break
        page += 1
        polite_sleep(0.5, 1.2)
    # fallback: gather product links from sitemap urls collected earlier
    for s in sitemap_urls:
        if len(found) >= max_links:
            break
        try:
            r = session.get(s, headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=8)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, 'html.parser')
            for a in soup.select('a[href*="/product/"]'):
                href = urljoin(base_url, a.get('href'))
                if href not in found:
                    found.append(href)
        except Exception:
            continue
    # dedupe and return
    return list(dict.fromkeys(found))

# ---------- Main ----------
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', default='https://afroglamourcosmetics.com/', help='Base site URL')
    parser.add_argument('--output-dir', default='./out', help='Directory to write CSV/XLSX')
    parser.add_argument('--max-products', type=int, default=200, help='Maximum products to fetch')
    parser.add_argument('--delay-min', type=float, default=0.8, help='Minimum politeness delay (sec)')
    parser.add_argument('--delay-max', type=float, default=1.6, help='Maximum politeness delay (sec)')
    parser.add_argument('--selenium', action='store_true', help='Use Selenium (headless) to render pages')
    parser.add_argument('--headless', action='store_true', help='If using selenium, run headless')
    args = parser.parse_args()

    base_url = args.base_url.rstrip('/') + '/'
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # check robots
    allowed, blocking = check_robots_txt(base_url)
    if not allowed:
        print("Crawling disallowed by robots.txt for the paths we need:", blocking)
        print("Aborting to respect robots.txt. If you control the site and want to allow scraping, update robots.txt.")
        sys.exit(1)
    else:
        print("robots.txt checked: no blocking disallow found for /shop/product paths (proceeding).")

    session = requests.Session()
    session.headers.update({"User-Agent": DEFAULT_USER_AGENT})

    # optional selenium driver
    driver = None
    use_selenium = args.selenium
    if use_selenium:
        if not SELENIUM_AVAILABLE:
            print("Selenium requested but not available in environment. Install selenium and a webdriver.")
            sys.exit(1)
        options = ChromeOptions()
        if args.headless:
            options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        driver = webdriver.Chrome(options=options)

    print("Discovering product links (this may take a while)...")
    links = discover_product_links(session, base_url, max_pages=300, max_links=args.max_products*2)
    print(f"Discovered {len(links)} candidate links. Will attempt to fetch up to {args.max_products} product pages.")

    products = []
    seen = set()
    for i, link in enumerate(links):
        if len(products) >= args.max_products:
            break
        if link in seen:
            continue
        seen.add(link)
        try:
            html = fetch_url(session, link, selenium_driver=driver, use_selenium=use_selenium)
            data = parse_product_page(html, link)
            products.append(data)
            print(f"[{len(products)}] scraped: {data.get('Product Name')[:80]} -- {link}")
        except Exception as e:
            print("Failed to fetch/parse", link, ":", str(e))
        polite_sleep(args.delay_min, args.delay_max)

    # close selenium if used
    if driver:
        driver.quit()

    if not products:
        print("No products scraped. Exiting.")
        sys.exit(1)

    df = pd.DataFrame(products)
    # normalize whitespace
    for c in df.columns:
        df[c] = df[c].astype(str).apply(lambda x: re.sub(r'\s+', ' ', x).strip())

    # save results
    csv_path = out_dir / 'afroglamour_products.csv'
    xlsx_path = out_dir / 'afroglamour_products.xlsx'
    df.to_csv(csv_path, index=False)
    df.to_excel(xlsx_path, index=False)
    print("Saved products to:", csv_path, xlsx_path)

    # grouped ingredient table
    ingredient_rows = []
    for _, r in df.iterrows():
        ing_text = r.get('Ingredients', '')
        if not ing_text or ing_text.lower() in ('', 'n/a'):
            continue
        parts = re.split(r',|;|/| and ', ing_text)
        for p in parts:
            p_clean = p.strip().lower()
            if not p_clean:
                continue
            ingredient_rows.append({'Ingredient': p_clean, 'Product ID': r.get('Product ID', ''), 'Product Name': r.get('Product Name', '')})

    if ingredient_rows:
        ingr_df = pd.DataFrame(ingredient_rows)
        ingr_group = ingr_df.groupby('Ingredient').agg({
            'Product ID': lambda x: ', '.join(sorted(set(x))),
            'Product Name': lambda x: ', '.join(sorted(set(x))),
            'Ingredient': 'size'
        }).rename(columns={'Ingredient': 'Count'}).reset_index().sort_values('Count', ascending=False)
    else:
        ingr_group = pd.DataFrame(columns=['Ingredient','Product ID','Product Name','Count'])

    ing_csv = out_dir / 'afroglamour_ingredients_grouped.csv'
    ing_xlsx = out_dir / 'afroglamour_ingredients_grouped.xlsx'
    ingr_group.to_csv(ing_csv, index=False)
    ingr_group.to_excel(ing_xlsx, index=False)
    print("Saved grouped ingredients to:", ing_csv, ing_xlsx)

    print("Done. Files are in:", out_dir.resolve())

if __name__ == '__main__':
    main()
