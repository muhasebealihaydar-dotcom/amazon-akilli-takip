"""Amazon.com.tr iki aşamalı kazıyıcı (Stage-1 Keşif + Stage-2 Ürün & AOD Doğrulama)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import quote_plus, urlparse

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

from scrapers import fold_tr, parse_tr_price, tr_lower, word_match

logger = logging.getLogger("akilli_takip.amazon")

CHROME_HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "accept-language": "tr-TR,tr;q=0.9,en-US;q=0.8",
    "referer": "https://www.amazon.com.tr/",
    "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "same-origin",
    "sec-fetch-user": "?1",
    "upgrade-insecure-requests": "1",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}

_ASIN_PATTERNS = [
    re.compile(r"/(?:dp|gp/product|gp/aw/d|product|offer-listing|ASIN)/([A-Z0-9]{10})(?:[/?#&]|$)", re.I),
    re.compile(r"[?&]asin=([A-Z0-9]{10})(?:[&#]|$)", re.I),
]
_BARE_ASIN_RE = re.compile(r"^[A-Z0-9]{10}$", re.I)
_SHORT_DOMAINS = ("amzn.eu", "a.co", "amzn.to", "amzn.asia", "amzn.in")

# Sayfa altı önerilen/sponsorlu bloklar — fiyat çekiminde ASLA kullanılmaz
_UNRELATED_CONTAINER_SELECTORS = (
    "#sims-consolidated",
    "#sp_detail",
    "#sp_detail2",
    "#rhf",
    "#HLCXComparisonWidget_feature_div",
    "#comparison_table",
    "#similarities_feature_div",
    "#dp-ads-center-promo",
    ".a-carousel-container",
    "#dpx-btf-hlcx-comparison_feature_div",
)

# PS5 kuralında konsol bundle içinde geçmesine izin verilebilecek paket içerikleri
_PS5_BUNDLE_ALLOWED_WORDS = {
    "dualsense",
    "kontrol cihazi",
    "kontrolcusu",
    "controller",
    "fc 24",
    "fc 25",
    "fc 26",
    "fifa",
    "gta",
    "spider-man oyun",
    "last of us",
    "god of war",
    "elden ring",
    "gran turismo",
    "call of duty",
    "nba 2k",
    "mortal kombat",
    "hogwarts",
    "assassin's creed",
    "cyberpunk",
}

# PS5 kuralında konsol olsa bile tek başına aksesuar/oyun olduğunu gösteren güçlü sinyaller
_PS5_HARD_NON_CONSOLE_CUES = (
    "pulse 3d",
    "pulse elite",
    "kulaklik",
    "headset",
    "sarj istasyonu",
    "sarj standi",
    "direksiyon",
    "pedal",
    "vr2",
    "psvr",
    "playstation portal",
    "portal remote",
    "sadece oyun",
    "standart surum oyun",
    "standard edition game",
    "ps5 oyun",
    "ps5 oyunu",
    "faceplate",
    "tasima cantasi",
    "sogutucu fan",
    "sticker",
    "koruyucu kilif",
    "hdmi kablo",
)

_PHONE_POSITIVE_CUES = (
    "iphone",
    "samsung galaxy",
    "galaxy s",
    "galaxy a",
    "galaxy z",
    "galaxy m",
    "xiaomi",
    "redmi",
    "poco",
    "honor",
    "huawei",
    "oppo",
    "realme",
    "vivo",
    "oneplus",
    "nothing phone",
    "google pixel",
    "tecno",
    "infinix",
    "general mobile",
    "omx",
    "cep telefonu",
    "akilli telefon",
    "smartphone",
)


def canonical_amazon_url(asin: str) -> str:
    return f"https://www.amazon.com.tr/dp/{asin.upper().strip()}"


def create_session(warmup: bool = True) -> cffi_requests.Session:
    """Chrome 124 parmak izli curl_cffi oturumu oluşturur ve Amazon.com.tr ile ısındırır."""
    session = cffi_requests.Session(impersonate="chrome124")
    session.headers.update(CHROME_HEADERS)
    if warmup:
        try:
            session.get("https://www.amazon.com.tr/", timeout=12)
        except Exception as exc:
            logger.debug("Amazon ana sayfa warm-up atlandı: %s", exc)
    return session


def extract_asin(url_or_text: str | None, session: Any = None) -> str | None:
    """Amazon linkinden, kısa linkten (amzn.eu / a.co) veya doğrudan metinden 10 haneli ASIN çıkarır."""
    if not url_or_text:
        return None
    text = str(url_or_text).strip()
    if not text:
        return None

    # Doğrudan 10 karakter ASIN verilmişse (en az 1 harf ve 1 rakam veya B0 ile başlar)
    if _BARE_ASIN_RE.match(text) and (text.upper().startswith("B0") or any(c.isdigit() for c in text)):
        return text.upper()

    for pat in _ASIN_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(1).upper()

    # Metin içinde gömülü URL varsa çıkar
    url_match = re.search(r"https?://[^\s<>\"']+", text)
    target_url = url_match.group(0) if url_match else text

    # Kısa link yönlendirmesi (amzn.eu, a.co, amzn.to)
    try:
        parsed = urlparse(target_url if target_url.startswith("http") else f"https://{target_url}")
        host = (parsed.netloc or "").lower()
        if any(d in host for d in _SHORT_DOMAINS):
            sess = session or create_session(warmup=False)
            resp = sess.get(
                target_url if target_url.startswith("http") else f"https://{target_url}",
                allow_redirects=True,
                timeout=12,
            )
            final_url = str(getattr(resp, "url", "") or "")
            for pat in _ASIN_PATTERNS:
                m = pat.search(final_url)
                if m:
                    return m.group(1).upper()
    except Exception as exc:
        logger.warning("Kısa link çözümlenemedi (%s): %s", target_url, exc)

    # Son çare: URL path segmentlerinde B0XXXXXXXX ara
    m_b0 = re.search(r"/(B0[A-Z0-9]{8})(?:[/?#&]|$)", target_url, re.I)
    if m_b0:
        return m_b0.group(1).upper()

    return None


def is_amazon_blocked(html: str, status_code: int = 200) -> bool:
    """Amazon CAPTCHA / bot doğrulaması veya 503 erişim kısıtını tespit eder (asla aşmaya çalışmaz)."""
    if status_code in (403, 429, 503):
        return True
    if not html:
        return True
    low = html.lower()
    block_markers = (
        "validatecaptcha",
        "opfcaptcha",
        "type the characters you see",
        "enter the characters you see below",
        "robot check",
        "sorry! something went wrong",
        "api-services-support@amazon.com",
        "gördüğünüz karakterleri yazın",
    )
    return any(m in low for m in block_markers)


def clean_seller_name(raw_text: str | None) -> str:
    """Amazon satıcı alanındaki tekrarları ve kalıp ifadeleri temizler."""
    if not raw_text:
        return ""
    text = re.sub(r"\s+", " ", str(raw_text)).strip()
    if not text:
        return ""

    # Amazon Depo / Amazon.com.tr öncelikli eşleşme
    folded = fold_tr(text)
    if "amazon depo" in folded or "amazon warehouse" in folded:
        return "Amazon Depo"

    # "Satıcı:" / "Gönderici:" kalıplarını temizle (tekrarlı "Satıcı X X Satıcı X" dahil)
    m_satici = re.search(r"Satıcı\s*:?\s*(.+?)(?:\s+Satıcı\b|\s+Gönderici|\s+İade|\s+Ödeme|$)", text, re.I)
    if m_satici:
        text = m_satici.group(1).strip()

    text = re.sub(r"\btarafından satılır.*$", "", text, flags=re.I).strip()
    text = re.sub(r"^Satıcı\s*:?\s*", "", text, flags=re.I).strip()
    text = re.sub(r"\s+Satıcı\s*:?.*$", "", text, flags=re.I).strip()
    text = re.sub(r"\s+ve gönderilir\.?$", "", text, flags=re.I).strip()
    text = text.strip(" .:-|,;")

    if not text:
        return ""

    # Tekrarlanan satıcı adını temizle: "VATAN BİLGİSAYAR VATAN BİLGİSAYAR" veya 3x tekrar
    words = text.split()
    n = len(words)
    for parts in (2, 3):
        if n >= parts and n % parts == 0:
            chunk = n // parts
            first_fold = [fold_tr(w) for w in words[:chunk]]
            if all([fold_tr(w) for w in words[i * chunk : (i + 1) * chunk]] == first_fold for i in range(1, parts)):
                text = " ".join(words[:chunk])
                break

    # Bazen aynı ifade arada küçük fark olmadan 2 kez geçer
    m_dup = re.match(r"^(.+?)\s+\1$", text, re.I)
    if m_dup:
        text = m_dup.group(1).strip()

    if fold_tr(text) in ("amazon", "amazon.com.tr", "amazon turkiye"):
        return "Amazon.com.tr"
    if "amazon depo" in fold_tr(text):
        return "Amazon Depo"

    return text[:80]


def _extract_price_from_node(node: Any) -> float | None:
    """Bir HTML düğümünden Amazon fiyatını okur."""
    if node is None:
        return None
    offscreen = node.select_one("span.a-offscreen")
    if offscreen:
        val = parse_tr_price(offscreen.get_text(" ", strip=True))
        if val:
            return val
    whole = node.select_one("span.a-price-whole")
    if whole:
        w_txt = whole.get_text("", strip=True).rstrip(",.")
        frac = node.select_one("span.a-price-fraction")
        f_txt = frac.get_text("", strip=True) if frac else "00"
        val = parse_tr_price(f"{w_txt},{f_txt}")
        if val:
            return val
    return parse_tr_price(node.get_text(" ", strip=True))


def parse_aod_offers_html(html: str) -> dict:
    """aodAjaxMain HTML yanıtından o ASIN'e ait tüm satıcı tekliflerini ayrıştırır."""
    soup = BeautifulSoup(html, "lxml")
    offers: list[dict] = []

    offer_nodes = []
    pinned = soup.select_one("#aod-pinned-offer")
    if pinned:
        offer_nodes.append(pinned)
    offer_nodes.extend(soup.select("#aod-offer"))

    seen_keys: set[tuple] = set()
    for node in offer_nodes:
        price_el = (
            node.select_one(".a-price")
            or node.select_one("#aod-price-0")
            or node.select_one(".a-price .a-offscreen")
        )
        price = _extract_price_from_node(price_el) if price_el else None
        if not price:
            continue

        sold_by_node = (
            node.select_one("#aod-offer-soldBy a")
            or node.select_one("#aod-offer-soldBy .a-col-right")
            or node.select_one("#aod-offer-soldBy")
        )
        seller = clean_seller_name(sold_by_node.get_text(" ", strip=True) if sold_by_node else "")
        if not seller:
            seller = "Amazon Satıcısı"

        heading_node = node.select_one("#aod-offer-heading") or node.select_one(".a-text-bold")
        cond_raw = re.sub(r"\s+", " ", heading_node.get_text(" ", strip=True)).strip() if heading_node else "Yeni"
        cond_fold = fold_tr(cond_raw)
        seller_fold = fold_tr(seller)

        is_amazon_depo = ("amazon depo" in seller_fold) or ("warehouse" in seller_fold)
        is_used = (
            is_amazon_depo
            or "ikinci el" in cond_fold
            or "kullanilmis" in cond_fold
            or "used" in cond_fold
            or "yenilenmis" in cond_fold
            or "kutu acik" in cond_fold
        )

        key = (round(price, 2), fold_tr(seller), cond_fold)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        offers.append(
            {
                "price": price,
                "seller": seller,
                "condition": cond_raw or ("İkinci El" if is_used else "Yeni"),
                "is_used": is_used,
                "is_amazon_depo": is_amazon_depo,
            }
        )

    offers.sort(key=lambda x: x["price"])
    new_offers = [o for o in offers if not o["is_used"]]
    depo_offers = [o for o in offers if o["is_amazon_depo"] or o["is_used"]]
    # Amazon Depo satıcılı teklifleri önceliklendir
    depo_offers.sort(key=lambda x: (0 if x["is_amazon_depo"] else 1, x["price"]))

    return {
        "ok": True,
        "blocked": False,
        "offers": offers,
        "best_new": new_offers[0] if new_offers else None,
        "best_depo": depo_offers[0] if depo_offers else None,
    }


def fetch_aod_offers(session: Any, asin: str) -> dict:
    """Tek bir ASIN'in tüm satın alma seçeneklerini (Yeni & Amazon Depo) çeker."""
    url = f"https://www.amazon.com.tr/gp/product/ajax/aodAjaxMain?asin={asin.upper()}&pc=dp"
    try:
        resp = session.get(url, timeout=15)
        html = resp.text or ""
        if is_amazon_blocked(html, resp.status_code):
            logger.warning("Amazon AOD bot doğrulaması / kısıt algılandı (%s, HTTP %s)", asin, resp.status_code)
            return {"ok": False, "blocked": True, "offers": [], "best_new": None, "best_depo": None}
        return parse_aod_offers_html(html)
    except Exception as exc:
        logger.warning("Amazon AOD isteği hatası (%s): %s", asin, exc)
        return {"ok": False, "blocked": False, "offers": [], "best_new": None, "best_depo": None}


def parse_product_page_html(html: str, asin: str) -> dict:
    """Amazon.com.tr ürün sayfası HTML'ini yalnızca ana ürün bloğundan ayrıştırır."""
    soup = BeautifulSoup(html, "lxml")

    # Başlık
    title_el = soup.select_one("#productTitle")
    title = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip() if title_el else ""

    # Breadcrumbs (kategori yolu)
    breadcrumbs: list[str] = []
    bc_div = soup.select_one("#wayfinding-breadcrumbs_feature_div")
    if bc_div:
        for a in bc_div.select("a.a-link-normal, li span.a-list-item a"):
            txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
            if txt and txt not in breadcrumbs:
                breadcrumbs.append(txt)

    # Ürün Görseli
    image_url = ""
    img_el = soup.select_one("#landingImage") or soup.select_one("#imgTagWrapperId img")
    if img_el:
        image_url = (img_el.get("data-old-hires") or "").strip()
        if not image_url:
            dyn_raw = img_el.get("data-a-dynamic-image")
            if dyn_raw:
                try:
                    dyn = json.loads(dyn_raw)
                    if isinstance(dyn, dict) and dyn:
                        # En yüksek çözünürlüklü görseli seç
                        best_img = max(
                            dyn.items(),
                            key=lambda kv: (kv[1][0] * kv[1][1]) if isinstance(kv[1], list) and len(kv[1]) >= 2 else 0,
                        )
                        image_url = best_img[0]
                except Exception:
                    pass
        if not image_url:
            src = (img_el.get("src") or "").strip()
            if src.startswith("http"):
                image_url = src

    # Stok durumu kontrolü
    out_of_stock_box = soup.select_one("#outOfStock")
    avail_el = soup.select_one("#availability")
    avail_text = fold_tr(avail_el.get_text(" ", strip=True) if avail_el else "")
    unqualified_buybox = soup.select_one("#unqualifiedBuyBox") is not None

    explicitly_unavailable = (
        out_of_stock_box is not None
        or "stokta yok" in avail_text
        or "su anda mevcut degil" in avail_text
        or "mevcut degil" in avail_text
        or "currently unavailable" in avail_text
    )
    in_stock = not explicitly_unavailable

    # Ana fiyat konteyneri — kesinlikle önerilen/sponsorlu ürün blokları hariç!
    price: float | None = None
    orig_price: float | None = None

    price_containers = []
    for sel in (
        "#corePriceDisplay_desktop_feature_div",
        "#apex_desktop",
        "#corePrice_desktop",
        "#corePrice_feature_div",
        "#desktop_buybox",
        "#buybox",
    ):
        el = soup.select_one(sel)
        if el:
            price_containers.append(el)

    # centerCol sadece son çare olarak ve altındaki önerilen bloklar hariç tutularak kullanılır
    if not price_containers:
        center = soup.select_one("#centerCol")
        if center:
            price_containers.append(center)

    for container in price_containers:
        # Önerilen/benzer ürün bloklarının içinde değilse kontrol et
        for p_sel in (
            ".priceToPay",
            ".apexPriceToPay",
            "#price_inside_buybox",
            "#priceblock_ourprice",
            "#priceblock_dealprice",
            "#newBuyBoxPrice",
        ):
            p_node = container.select_one(p_sel)
            if p_node and not _is_inside_unrelated(p_node):
                val = _extract_price_from_node(p_node)
                if val:
                    price = val
                    break
        if price is None:
            # Çizili olmayan ilk .a-price
            for p_node in container.select("span.a-price"):
                classes = p_node.get("class") or []
                if "a-text-price" in classes:
                    continue
                if _is_inside_unrelated(p_node):
                    continue
                val = _extract_price_from_node(p_node)
                if val:
                    price = val
                    break

        # Çizili liste fiyatı (sadece ana fiyat bloğu içinde!)
        if orig_price is None:
            for o_sel in (
                ".basisPrice span.a-offscreen",
                ".basisPrice .a-price",
                "span.a-price.a-text-price span.a-offscreen",
                "span.a-price.a-text-price",
            ):
                o_node = container.select_one(o_sel)
                if o_node and not _is_inside_unrelated(o_node):
                    oval = _extract_price_from_node(o_node)
                    if oval:
                        orig_price = oval
                        break

        if price is not None:
            break

    # Çizili fiyat güncel fiyattan düşük veya eşitse anlamsızdır
    if price is not None and orig_price is not None and orig_price <= price:
        orig_price = None

    # Satıcı bilgisi
    seller = ""
    # 1. Tabular buybox içindeki "Satıcı" satırı
    tab_bb = soup.select_one("#tabular-buybox")
    if tab_bb:
        for row in tab_bb.select(".tabular-buybox-text"):
            attr = (row.get("tabular-attribute-name") or "").strip()
            if fold_tr(attr) in ("satici", "sold by"):
                seller = clean_seller_name(row.get_text(" ", strip=True))
                if seller:
                    break
        if not seller:
            # Label/value çifti kontrolü
            labels = tab_bb.select(".tabular-buybox-label")
            texts = tab_bb.select(".tabular-buybox-text")
            for lbl, txt in zip(labels, texts):
                if "satici" in fold_tr(lbl.get_text(" ", strip=True)):
                    seller = clean_seller_name(txt.get_text(" ", strip=True))
                    if seller:
                        break

    if not seller:
        for s_sel in (
            "#merchantInfoFeature_feature_div",
            "#sellerProfileTriggerId",
            "#merchant-info",
            "#exports_desktop_qualifiedBuybox_tlc_feature_div",
        ):
            s_el = soup.select_one(s_sel)
            if s_el:
                candidate = clean_seller_name(s_el.get_text(" ", strip=True))
                if candidate:
                    seller = candidate
                    break

    condition_label = "Amazon Depo - İkinci El" if "amazon depo" in fold_tr(seller) else "Yeni"
    if price is None and not unqualified_buybox:
        in_stock = False

    return {
        "ok": True,
        "blocked": False,
        "asin": asin.upper(),
        "url": canonical_amazon_url(asin),
        "title": title,
        "price": price,
        "orig_price": orig_price,
        "seller": seller,
        "in_stock": in_stock,
        "condition_label": condition_label,
        "image_url": image_url,
        "breadcrumbs": breadcrumbs,
        "breadcrumbs_text": " > ".join(breadcrumbs),
        "unqualified_buybox": unqualified_buybox,
        "is_depo_verified": "amazon depo" in fold_tr(seller),
        "error": "",
    }


def _is_inside_unrelated(node: Any) -> bool:
    """Düğümün önerilen/sponsorlu ürün konteynerlerinin içinde olup olmadığını kontrol eder."""
    cur = node
    while cur is not None and getattr(cur, "name", None):
        el_id = cur.get("id") or ""
        classes = cur.get("class") or []
        if el_id in (
            "sims-consolidated",
            "sp_detail",
            "sp_detail2",
            "rhf",
            "HLCXComparisonWidget_feature_div",
            "comparison_table",
            "similarities_feature_div",
            "dp-ads-center-promo",
        ):
            return True
        if "a-carousel-container" in classes or "sp_desktop_sponsored_label" in classes:
            return True
        cur = cur.parent
    return False


def fetch_product_page(
    session: Any,
    url_or_asin: str,
    prefer_depo: bool = False,
) -> dict:
    """Stage-2: Tek bir ürünün Amazon.com.tr detay sayfasını (+ gerekirse AOD tekliflerini) doğrular."""
    asin = extract_asin(url_or_asin, session=session)
    if not asin:
        return {
            "ok": False,
            "blocked": False,
            "asin": "",
            "url": url_or_asin,
            "title": "",
            "price": None,
            "orig_price": None,
            "seller": "",
            "in_stock": False,
            "condition_label": "Yeni",
            "image_url": "",
            "breadcrumbs": [],
            "breadcrumbs_text": "",
            "is_depo_verified": False,
            "error": "Geçerli bir Amazon ASIN kodu çıkarılamadı.",
        }

    url = canonical_amazon_url(asin)
    try:
        resp = session.get(url, timeout=18)
        html = resp.text or ""
    except Exception as exc:
        logger.warning("Amazon ürün sayfası erişim hatası (%s): %s", asin, exc)
        return {
            "ok": False,
            "blocked": False,
            "asin": asin,
            "url": url,
            "title": "",
            "price": None,
            "orig_price": None,
            "seller": "",
            "in_stock": False,
            "condition_label": "Yeni",
            "image_url": "",
            "breadcrumbs": [],
            "breadcrumbs_text": "",
            "is_depo_verified": False,
            "error": f"Amazon bağlantı hatası: {exc}",
        }

    if is_amazon_blocked(html, resp.status_code):
        logger.warning("Amazon bot doğrulaması / 503 algılandı (%s, HTTP %s)", asin, resp.status_code)
        return {
            "ok": False,
            "blocked": True,
            "asin": asin,
            "url": url,
            "title": "",
            "price": None,
            "orig_price": None,
            "seller": "",
            "in_stock": False,
            "condition_label": "Yeni",
            "image_url": "",
            "breadcrumbs": [],
            "breadcrumbs_text": "",
            "is_depo_verified": False,
            "error": "Amazon geçici bot doğrulaması / 503 döndürdü; güvenli şekilde atlandı.",
        }

    if resp.status_code == 404:
        return {
            "ok": False,
            "blocked": False,
            "asin": asin,
            "url": url,
            "title": "",
            "price": None,
            "orig_price": None,
            "seller": "",
            "in_stock": False,
            "condition_label": "Yeni",
            "image_url": "",
            "breadcrumbs": [],
            "breadcrumbs_text": "",
            "is_depo_verified": False,
            "error": "Amazon ürün sayfası bulunamadı (404).",
        }

    data = parse_product_page_html(html, asin)

    # Amazon bazen HTTP 200 ile #productTitle içermeyen boş/kısıtlı kabuk sayfa döndürür.
    # Bunu yanlışlıkla "Stokta Yok" saymamak için blocked=True olarak zarifçe yakala.
    if not data.get("title"):
        logger.warning("Amazon eksik/kısıtlı kabuk sayfa döndürdü (%s, len=%d)", asin, len(html))
        data["ok"] = False
        data["blocked"] = True
        data["error"] = "Amazon eksik/kısıtlı sayfa döndürdü (ürün bloğu yok); güvenli şekilde atlandı."
        return data

    # AOD doğrulama: Amazon Depo aramasında veya #unqualifiedBuyBox / fiyat eksikliğinde
    need_aod = prefer_depo or data.get("unqualified_buybox") or (data["price"] is None)
    if need_aod:
        aod = fetch_aod_offers(session, asin)
        if aod.get("blocked"):
            # Sayfadan fiyat okunduysa onu koru, okunmadıysa blocked işaretle
            if data["price"] is None:
                data["blocked"] = True
                data["ok"] = False
                data["error"] = "Amazon teklif listesi (AOD) erişim kısıtı verdi."
        elif prefer_depo:
            best_depo = aod.get("best_depo")
            if best_depo:
                data["price"] = best_depo["price"]
                data["seller"] = best_depo["seller"]
                cond = best_depo["condition"]
                if "amazon depo" in fold_tr(best_depo["seller"]):
                    data["condition_label"] = f"Amazon Depo - {cond}" if "amazon depo" not in fold_tr(cond) else cond
                else:
                    data["condition_label"] = cond
                data["in_stock"] = True
                data["is_depo_verified"] = True
            else:
                data["is_depo_verified"] = False
        elif data["price"] is None:
            best_new = aod.get("best_new")
            if best_new:
                data["price"] = best_new["price"]
                data["seller"] = best_new["seller"]
                data["condition_label"] = best_new["condition"] or "Yeni"
                data["in_stock"] = True

    return data


def parse_search_results_html(html: str, is_depo_search: bool = False, max_results: int = 20) -> list[dict]:
    """Amazon.com.tr arama sonuç kartlarını ayrıştırır (Stage-1 Keşif)."""
    soup = BeautifulSoup(html, "lxml")
    items: list[dict] = []
    seen_asins: set[str] = set()

    cards = soup.select('div[data-component-type="s-search-result"][data-asin]')
    for card in cards:
        asin = (card.get("data-asin") or "").strip().upper()
        if not asin or len(asin) != 10 or asin in seen_asins:
            continue

        # Sponsorlu reklam kartlarını atla
        card_text_low = fold_tr(card.get_text(" ", strip=True)[:200])
        if "sponsorlu" in card_text_low or "sponsored" in card_text_low:
            if card.select_one(".puis-sponsored-label-text, .s-label-popover-default"):
                continue

        # Başlık
        title_el = (
            card.select_one("h2 a span")
            or card.select_one("h2 span")
            or card.select_one("a.a-link-normal span.a-text-normal")
        )
        title = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip() if title_el else ""
        if not title:
            continue

        # Fiyatlar
        search_price: float | None = None
        search_orig_price: float | None = None
        for p_node in card.select("span.a-price"):
            classes = p_node.get("class") or []
            if "a-text-price" in classes:
                if search_orig_price is None:
                    search_orig_price = _extract_price_from_node(p_node)
            else:
                if search_price is None:
                    search_price = _extract_price_from_node(p_node)

        # İkinci el / Amazon Depo ipucu
        full_card_fold = fold_tr(card.get_text(" ", strip=True))
        has_used_offer = is_depo_search or ("ikinci el" in full_card_fold) or ("kullanilmis" in full_card_fold)
        depo_hint_price = search_price if is_depo_search else None
        if not depo_hint_price and has_used_offer:
            m_used = re.search(r"(?:ikinci el|kullanilmis|daha fazla satin alma).*?(\d[\d\.\,]+)\s*tl", full_card_fold)
            if m_used:
                depo_hint_price = parse_tr_price(m_used.group(1))

        # Görsel
        img_el = card.select_one("img.s-image")
        image_url = (img_el.get("src") or "").strip() if img_el else ""

        seen_asins.add(asin)
        items.append(
            {
                "asin": asin,
                "url": canonical_amazon_url(asin),
                "title": title,
                "search_price": search_price,
                "search_orig_price": search_orig_price,
                "has_used_offer": has_used_offer,
                "depo_hint_price": depo_hint_price,
                "image_url": image_url,
            }
        )
        if len(items) >= max_results:
            break

    return items


def search_amazon_products(
    session: Any,
    keyword: str,
    category: str = "",
    max_results: int = 20,
) -> dict:
    """Stage-1: Amazon.com.tr arama sonuçlarından aday ürünleri toplar."""
    q = quote_plus(keyword.strip())
    url = f"https://www.amazon.com.tr/s?k={q}"
    if category and category.strip():
        url += f"&i={quote_plus(category.strip())}"
    try:
        resp = session.get(url, timeout=18)
        html = resp.text or ""
        if is_amazon_blocked(html, resp.status_code):
            logger.warning("Amazon arama bot doğrulaması / kısıt (%s, HTTP %s)", keyword, resp.status_code)
            return {
                "ok": False,
                "blocked": True,
                "items": [],
                "error": "Amazon arama sayfası geçici erişim kısıtı verdi.",
            }
        items = parse_search_results_html(
            html,
            is_depo_search=(category.strip().lower() == "warehouse-deals"),
            max_results=max_results,
        )
        return {"ok": True, "blocked": False, "items": items, "error": ""}
    except Exception as exc:
        logger.warning("Amazon arama hatası (%s): %s", keyword, exc)
        return {"ok": False, "blocked": False, "items": [], "error": str(exc)}


def search_amazon_depo_phones(
    session: Any,
    keyword: str = "cep telefonu",
    max_results: int = 20,
) -> dict:
    """Stage-1: Amazon Depo (warehouse-deals) kutusu açılmış cep telefonlarını tarar."""
    return search_amazon_products(
        session=session,
        keyword=keyword or "cep telefonu",
        category="warehouse-deals",
        max_results=max_results,
    )


# ----------------------------------------------------------------------
# Stage-2 Çift Aşamalı Kural & Kategori Doğrulayıcı
# ----------------------------------------------------------------------
def _extract_screen_inches(title: str) -> float | None:
    """Monitör başlığından ekran boyutunu (inç) çıkarır."""
    ft = fold_tr(title)
    # 21.5", 23.8 inç, 24'', 27 inch, 23,8"
    patterns = [
        r'(\d{2}(?:[.,]\d{1,2})?)\s*(?:"|\'\'|″|inc|inch)',
        r"\b(1[4-9](?:[.,]\d)?|2[0-9](?:[.,]\d)?|3[0-9](?:[.,]\d)?)\s*(?:inc|inch)\b",
    ]
    for pat in patterns:
        m = re.search(pat, ft)
        if m:
            try:
                val = float(m.group(1).replace(",", "."))
                if 10.0 <= val <= 65.0:
                    return val
            except ValueError:
                pass
    return None


def _is_ps5_rule(rule: dict) -> bool:
    rid = fold_tr(rule.get("id") or "")
    kw = fold_tr(rule.get("keyword") or "")
    name = fold_tr(rule.get("name") or "")
    return "ps5" in rid or "playstation 5" in kw or "playstation 5" in name or "ps5" in kw


def _is_monitor_rule(rule: dict) -> bool:
    rid = fold_tr(rule.get("id") or "")
    kw = fold_tr(rule.get("keyword") or "")
    name = fold_tr(rule.get("name") or "")
    return "monitor" in rid or "monitor" in kw or "monitor" in name


def _check_breadcrumbs(breadcrumbs: list[str] | str, rule: dict) -> tuple[bool, str]:
    """Breadcrumb segmentlerini analiz eder; üst kapsayıcı 'Cep Telefonları ve Aksesuarları' tuzağına düşmez."""
    if isinstance(breadcrumbs, str):
        segments = [s.strip() for s in breadcrumbs.split(">") if s.strip()]
    else:
        segments = [str(s).strip() for s in (breadcrumbs or []) if str(s).strip()]

    if not segments:
        return True, ""

    forbidden = [fold_tr(x) for x in (rule.get("forbidden_category_hints") or []) if x]
    required = [fold_tr(x) for x in (rule.get("required_category_hints") or []) if x]

    leaf_segs = [fold_tr(s) for s in segments[-2:]]
    final_leaf = leaf_segs[-1]

    # Yaprak kategori doğrudan required_category_hints ile uyuşuyorsa,
    # üst kategori "Cep Telefonları ve Aksesuarları" olsa bile telefon olduğu doğrulanmıştır!
    leaf_matches_required = any(req in final_leaf for req in required) if required else False

    for seg in leaf_segs:
        # "cep telefonlari ve aksesuarlari" gibi birleşik üst departmanı yaprak değilse atla
        if seg != final_leaf and "ve aksesuar" in seg and leaf_matches_required:
            continue
        for forb in forbidden:
            if not forb:
                continue
            if forb == "aksesuar" and "ve aksesuar" in seg and leaf_matches_required:
                continue
            if word_match(seg, forb) or (len(forb) >= 5 and forb in seg):
                return False, f"Yasaklı kategori yolu tespit edildi: {' > '.join(segments)} ('{forb}')"

    return True, ""


def _is_genuine_ps5_console_title(title: str) -> tuple[bool, str]:
    """PS5 başlığının gerçek oyun konsolu (veya konsol bundle paketi) olup olmadığını sıkı doğrular."""
    ft = fold_tr(title)

    # PlayStation 5 / PS5 geçmeli
    if "playstation 5" not in ft and not word_match(ft, "ps5"):
        return False, "Başlıkta PlayStation 5 / PS5 ibaresi yok."

    # Kesinlikle konsol olmayan tekil aksesuar / oyun sinyalleri
    for hard_cue in _PS5_HARD_NON_CONSOLE_CUES:
        if word_match(ft, hard_cue):
            return False, f"PS5 konsolu değil, aksesuar/oyun tespit edildi ('{hard_cue}')."

    console_cues = (
        "konsol",
        "console",
        "oyun konsolu",
        "slim",
        "diskli surum",
        "dijital surum",
        "digital edition",
        "disc edition",
        "chassis",
        "sasi",
    )
    has_console_cue = any(word_match(ft, c) for c in console_cues)
    if not has_console_cue:
        return False, "Başlıkta oyun konsolu ibaresi bulunmadı (muhtemelen oyun veya aksesuar)."

    # Eğer başlıkta kontrol cihazı / oyun adı varsa, SADECE gerçek konsol + bundle/paket ise izin ver
    has_accessory_or_game_mention = any(word_match(ft, w) for w in _PS5_BUNDLE_ALLOWED_WORDS)
    if has_accessory_or_game_mention:
        has_explicit_console = any(
            word_match(ft, c)
            for c in ("konsol", "console", "oyun konsolu", "slim", "dijital surum", "diskli surum", "digital edition")
        )
        has_bundle_context = (
            word_match(ft, "bundle")
            or word_match(ft, "paket")
            or "+" in title
            or word_match(ft, "konsol")
            or word_match(ft, "oyun konsolu")
        )
        # "DualSense Kablosuz Kontrol Cihazı - PS5 Slim Uyumlu" tuzağını yakala!
        if word_match(ft, "uyumlu") or word_match(ft, "icin"):
            if not (word_match(ft, "konsol") and (word_match(ft, "bundle") or "+" in title)):
                return False, "Konsol aksesuarı ('uyumlu/için' ibareli) elendi."
        if not (has_explicit_console and has_bundle_context):
            return False, "Tekil DualSense/oyun/aksesuar ilanı elendi (konsol paketi değil)."

    return True, ""


def validate_product_against_rule(
    product_data: dict,
    rule: dict,
    require_depo_offer: bool = False,
) -> tuple[bool, str, str]:
    """
    Stage-2 Çift Aşamalı Doğrulama.
    Dönüş: (gecerli_mi, reason_code, reason_detail)
    """
    title = (product_data.get("title") or product_data.get("name") or "").strip()
    price = product_data.get("price")
    if price is None:
        price = product_data.get("current_amazon_price")
    in_stock = bool(product_data.get("in_stock", True))
    breadcrumbs = product_data.get("breadcrumbs") or product_data.get("breadcrumbs_text") or []

    if not title:
        return False, "WRONG_CATEGORY_ACCESSORY", "Ürün başlığı okunamadı."

    if not in_stock or price is None or float(price) <= 0:
        return False, "OUT_OF_STOCK", "Ürün stokta değil veya geçerli Amazon fiyatı bulunamadı."

    price_f = float(price)

    # 1. Amazon Depo kuralı kontrolü
    if rule.get("rule_type") == "depo" and require_depo_offer:
        seller_fold = fold_tr(product_data.get("seller") or product_data.get("current_seller") or "")
        cond_fold = fold_tr(product_data.get("condition_label") or "")
        is_depo = bool(product_data.get("is_depo_verified")) or (
            "amazon depo" in seller_fold or "ikinci el" in cond_fold or "kullanilmis" in cond_fold
        )
        if not is_depo:
            return False, "NOT_DEPO_OFFER", "Üründe aktif Amazon Depo / kutusu açılmış teklif doğrulanamadı."

    # 2. Breadcrumb (Kategori yolu) kontrolü
    bc_ok, bc_reason = _check_breadcrumbs(breadcrumbs, rule)
    if not bc_ok:
        return False, "WRONG_CATEGORY_ACCESSORY", bc_reason

    # 3. PS5 kuralına özel sıkı konsol / bundle kontrolü
    if _is_ps5_rule(rule):
        ps5_ok, ps5_reason = _is_genuine_ps5_console_title(title)
        if not ps5_ok:
            return False, "WRONG_CATEGORY_ACCESSORY", ps5_reason

        # Fiyat aralığı kontrolü (PS5 için aksesuar elendikten veya önce fark etmez; açık sebep döner)
        min_p = float(rule.get("min_price") or 0.0)
        max_p = float(rule.get("max_price") or 0.0)
        if min_p > 0 and price_f < min_p:
            return (
                False,
                "PRICE_OUT_OF_RANGE",
                f"Fiyat ({price_f:,.2f} TL) kural alt sınırının ({min_p:,.2f} TL) altında.",
            )
        if max_p > 0 and price_f > max_p:
            return (
                False,
                "PRICE_OUT_OF_RANGE",
                f"Fiyat ({price_f:,.2f} TL) kural üst sınırının ({max_p:,.2f} TL) üzerinde.",
            )

        # Konsol dışı kalan diğer exclude_words (bundle izinli olanlar hariç)
        for ex in rule.get("exclude_words") or []:
            ex_f = fold_tr(ex)
            if ex_f in _PS5_BUNDLE_ALLOWED_WORDS:
                continue
            if word_match(title, ex):
                return False, "WRONG_CATEGORY_ACCESSORY", f"Hariç tutulan kelime tespit edildi: '{ex}'"

        return True, "", "PlayStation 5 konsol doğrulaması geçti."

    # 4. Monitör kuralına özel ekran boyutu (23 inç+) kontrolü
    if _is_monitor_rule(rule):
        inches = _extract_screen_inches(title)
        if inches is not None and inches < 23.0:
            return (
                False,
                "WRONG_CATEGORY_ACCESSORY",
                f"Monitör ekran boyutu ({inches}\") 23 inç alt sınırından küçük.",
            )

    # 5. Genel exclude_words kontrolü
    for ex in rule.get("exclude_words") or []:
        if word_match(title, ex):
            return False, "WRONG_CATEGORY_ACCESSORY", f"Aksesuar / hariç tutulan kelime tespit edildi: '{ex}'"

    # 6. Genel must_include_words kontrolü
    must_words = [w for w in (rule.get("must_include_words") or []) if w]
    if must_words and not any(word_match(title, w) for w in must_words):
        return (
            False,
            "WRONG_CATEGORY_ACCESSORY",
            f"Başlıkta zorunlu kelimelerden hiçbiri yok: {', '.join(must_words)}",
        )

    # 7. Telefon / Depo Telefon kuralı ek doğrulaması
    if rule.get("is_phone_rule"):
        bc_text = (
            " > ".join(breadcrumbs) if isinstance(breadcrumbs, list) else str(breadcrumbs or "")
        )
        bc_fold = fold_tr(bc_text)
        req_hints = [fold_tr(x) for x in (rule.get("required_category_hints") or []) if x]
        bc_confirmed = bool(bc_fold) and any(h in bc_fold for h in req_hints)
        title_confirmed = any(word_match(title, cue) for cue in _PHONE_POSITIVE_CUES)
        if not (bc_confirmed or title_confirmed):
            return (
                False,
                "WRONG_CATEGORY_ACCESSORY",
                "Ürünün gerçek bir cep telefonu olduğu başlık veya kategoriden doğrulanamadı.",
            )

    # 8. Fiyat aralığı kontrolü
    min_p = float(rule.get("min_price") or 0.0)
    max_p = float(rule.get("max_price") or 0.0)
    if min_p > 0 and price_f < min_p:
        return (
            False,
            "PRICE_OUT_OF_RANGE",
            f"Fiyat ({price_f:,.2f} TL) kural alt sınırının ({min_p:,.2f} TL) altında.",
        )
    if max_p > 0 and price_f > max_p:
        return (
            False,
            "PRICE_OUT_OF_RANGE",
            f"Fiyat ({price_f:,.2f} TL) kural üst sınırının ({max_p:,.2f} TL) üzerinde.",
        )

    return True, "", "Stage-2 kural doğrulaması geçti."
