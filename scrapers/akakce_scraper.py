"""Akakçe Türkiye piyasa kıyaslama kazıyıcısı ve akıllı ürün eşleştirici."""

from __future__ import annotations

import logging
import re
import statistics
from typing import Any
from urllib.parse import quote_plus

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

from scrapers import fold_tr, parse_tr_price, word_match

logger = logging.getLogger("akilli_takip.akakce")

AKAKCE_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.akakce.com/",
    "Upgrade-Insecure-Requests": "1",
}

_KNOWN_BRANDS = (
    "apple",
    "samsung",
    "xiaomi",
    "redmi",
    "poco",
    "honor",
    "huawei",
    "oppo",
    "realme",
    "vivo",
    "oneplus",
    "nothing",
    "google",
    "logitech",
    "razer",
    "steelseries",
    "corsair",
    "hyperx",
    "sony",
    "microsoft",
    "nintendo",
    "asus",
    "msi",
    "lg",
    "dell",
    "aoc",
    "viewsonic",
    "hp",
    "lenovo",
    "acer",
    "philips",
    "benq",
    "gigabyte",
    "casper",
    "monster",
    "jbl",
    "anker",
    "dyson",
    "philips",
    "bosch",
    "siemens",
    "arcelik",
    "beko",
)

# Sorgu temizlerken atılacak pazarlama / renk / garanti gürültü kelimeleri
_NOISE_PHRASES = (
    "turkiye garantili",
    "tr garantili",
    "resmi distributor garantili",
    "distributor garantili",
    "ithalatci garantili",
    "2 yil garantili",
    "2 yil garanti",
    "apple turkiye garantili",
    "samsung turkiye garantili",
    "sony eurasia garantili",
    "bilkom garantili",
    "kutu acik",
    "kutusu acilmis",
    "ikinci el",
    "yenilenmis",
    "dokunsal",
    "haptic",
    "kablosuz performans",
    "performans",
    "performance",
    "geri bildirim",
    "ozellikli",
    "kablosuz",
    "wireless",
    "sessiz tiklama",
    "sessiz",
    "ergonomik",
    "optik",
    "lazer",
    "sarjli",
    "yeni nesil",
    "turkce q",
    "q klavye",
    "edition",
    "surum",
    "surumu",
    "oyun konsolu",
    "cep telefonu",
    "akilli telefon",
    "col titanyum",
    "naturel titanyum",
    "siyah titanyum",
    "beyaz titanyum",
    "mavi titanyum",
    "uzay siyahi",
    "uzay grisi",
    "gece yarisi",
    "yildiz isigi",
    "acik gri",
    "koyu gri",
    "grafit",
    "titanyum",
    "siyah",
    "beyaz",
    "mavi",
    "yesil",
    "pembe",
    "mor",
    "kirmizi",
    "gumus",
    "altin",
    "lacivert",
    "turuncu",
    "sari",
    "gri",
    "gumus",
    "soluk gri",
    "black",
    "white",
    "graphite",
    "silver",
    "midnight",
    "starlight",
    "mouse",
    "fare",
    "klavye",
    "keyboard",
)

_ACCESSORY_WORDS = (
    "kilif",
    "cam",
    "ekran koruyucu",
    "koruyucu",
    "kablo",
    "adaptor",
    "sarj cihazi",
    "sarj aleti",
    "sarj istasyonu",
    "sarj standi",
    "mousepad",
    "mouse pad",
    "skates",
    "ayaklik",
    "yedek parca",
    "tasima cantasi",
    "canta",
    "aski",
    "monitor kolu",
    "sticker",
    "skin",
    "kapak",
    "faceplate",
    "kordon",
    "kayis",
    "tutucu",
    "lens koruyucu",
    "temizleme",
)

_CAPACITY_RE = re.compile(r"\b(32|64|128|256|512|825)\s*gb\b|\b([124])\s*tb\b", re.I)


def create_akakce_session() -> cffi_requests.Session:
    session = cffi_requests.Session(impersonate="chrome124")
    session.headers.update(AKAKCE_HEADERS)
    return session


def is_akakce_blocked(html: str, status_code: int = 200) -> bool:
    """Akakçe bot/Cloudflare doğrulaması veya erişim engelini zarifçe tespit eder (asla aşmaya çalışmaz)."""
    if status_code in (403, 429, 503):
        return True
    if not html:
        return True
    low = html.lower()
    markers = (
        "cf-browser-verification",
        "just a moment...",
        "attention required! | cloudflare",
        "g-recaptcha",
        "hcaptcha",
        "turnstile",
        "robot olmadığınızı",
        "güvenlik doğrulaması",
    )
    return any(m in low for m in markers)


def is_amazon_store(store_name: str | None) -> bool:
    return "amazon" in fold_tr(store_name or "")


def _extract_storage(text: str) -> str | None:
    """Depolama kapasitesini normalize eder (örn: '256gb', '1tb')."""
    ft = fold_tr(text)
    m = _CAPACITY_RE.search(ft)
    if not m:
        return None
    if m.group(1):
        return f"{m.group(1)}gb"
    if m.group(2):
        return f"{m.group(2)}tb"
    return None


def _extract_brand(text: str) -> str | None:
    ft = fold_tr(text)
    for b in _KNOWN_BRANDS:
        if word_match(ft, b):
            return b
    return None


def build_akakce_query(amazon_title: str) -> str:
    """Gürültülü Amazon başlığından Akakçe araması için temiz marka + model + kapasite sorgusu üretir."""
    if not amazon_title:
        return ""

    # Parantez içi garanti/renk notlarını temizle (ama kapasite içerenleri koru)
    def _clean_paren(match: re.Match) -> str:
        inner = match.group(1)
        if _CAPACITY_RE.search(fold_tr(inner)) or re.search(r"\b(slim|pro|max|plus|digital|dijital|diskli|disc|bluetooth|5g)\b", fold_tr(inner)):
            return " " + inner + " "
        return " "

    cleaned = re.sub(r"\(([^)]*)\)", _clean_paren, amazon_title)
    cleaned = re.sub(r"\[([^\]]*)\]", " ", cleaned)

    # Virgül / dikey çizgi / uzun tire sonrası pazarlama eklerini kes
    # Ancak kesilen kısımda depolama kapasitesi varsa (örn. "iPhone 17 Pro Max, 256 GB") koru
    storage_found = _extract_storage(cleaned)
    head = re.split(r"\s*[|,–—]\s*|\s+-\s+", cleaned, maxsplit=1)[0].strip()
    if len(head.split()) < 2:
        head = cleaned.replace("|", " ").replace(",", " ").replace("-", " ")

    # Kısa tire dışındaki noktalama işaretlerini sadeleştir (23.8" gibi değerleri bozma)
    head = re.sub(r"[/\\;:]", " ", head)
    head = re.sub(r"\s+", " ", head).strip()

    # Gürültü ifadelerini çıkar
    tokens = head.split()
    folded_head = fold_tr(head)
    # Çok kelimeli gürültü kalıplarını çıkar
    work = head
    for phrase in _NOISE_PHRASES:
        if " " in phrase:
            pat = re.compile(re.escape(phrase), re.I)
            if pat.search(fold_tr(work)):
                # Kelime bazlı güvenli temizlik
                p_words = phrase.split()
                w_list = work.split()
                out_w: list[str] = []
                i = 0
                while i < len(w_list):
                    seg = [fold_tr(x.strip(",.-")) for x in w_list[i : i + len(p_words)]]
                    if seg == p_words:
                        i += len(p_words)
                    else:
                        out_w.append(w_list[i])
                        i += 1
                work = " ".join(out_w)

    single_noise = {p for p in _NOISE_PHRASES if " " not in p}
    filtered_tokens: list[str] = []
    for tok in work.split():
        ft = fold_tr(tok.strip(",.-+"))
        if not ft:
            continue
        if ft in single_noise:
            continue
        filtered_tokens.append(tok.strip(",.-"))

    # Eğer başlıkta depolama kapasitesi vardıysa ve kesildiyse geri ekle
    if storage_found:
        joined_fold = fold_tr(" ".join(filtered_tokens))
        if not _extract_storage(joined_fold):
            num_part = re.sub(r"(gb|tb)$", "", storage_found)
            unit_part = "TB" if storage_found.endswith("tb") else "GB"
            filtered_tokens.extend([num_part, unit_part])

    # Çok kısa kaldıysa orijinal başlıktan ilk anlamlı kelimeleri al
    if len(filtered_tokens) < 2:
        filtered_tokens = [t.strip(",.-") for t in tokens[:5] if t.strip(",.-")]

    # Maksimum 7-8 token ile dengeli sorgu üret
    result = " ".join(filtered_tokens[:8]).strip()
    if len(result) > 70:
        result = " ".join(result.split()[:6])
    return result


def _extract_iphone_signature(text: str) -> tuple[str | None, str]:
    """iPhone nesli ve tier bilgisini çıkarır: ('17', 'pro max'), ('16', 'pro'), ('15', 'base')."""
    ft = fold_tr(text)
    m = re.search(r"\biphone\s*(1[0-9]|se)\b", ft)
    if not m:
        return None, ""
    gen = m.group(1)
    if re.search(r"\bpro\s*max\b", ft):
        tier = "pro max"
    elif re.search(r"\bpro\b", ft):
        tier = "pro"
    elif re.search(r"\bplus\b", ft):
        tier = "plus"
    elif re.search(r"\bair\b", ft):
        tier = "air"
    elif re.search(r"\bmini\b", ft):
        tier = "mini"
    elif re.search(r"\b16e\b|\b17e\b", ft) or re.search(r"\biphone\s*1[0-9]e\b", ft):
        tier = "e"
    else:
        tier = "base"
    return gen, tier


def _extract_galaxy_signature(text: str) -> tuple[str | None, str]:
    """Samsung Galaxy S/A/Z modelini çıkarır: ('s24', 'ultra'), ('a55', 'base')."""
    ft = fold_tr(text)
    m = re.search(r"\bgalaxy\s*([sazm]\d{2,3})\b", ft)
    if not m:
        m = re.search(r"\b(s2[0-9]|a[1-7][0-9]|z\s*fold\s*\d|z\s*flip\s*\d)\b", ft)
    if not m:
        return None, ""
    model = re.sub(r"\s+", "", m.group(1))
    if re.search(r"\bultra\b", ft):
        tier = "ultra"
    elif re.search(r"\bplus\b|\+", ft):
        tier = "plus"
    elif re.search(r"\bfe\b", ft):
        tier = "fe"
    elif re.search(r"\bedge\b", ft):
        tier = "edge"
    else:
        tier = "base"
    return model, tier


def _extract_mx_signature(text: str) -> str | None:
    """Logitech MX seri modelini ayırt eder ('mx master 4', 'mx master 3s', 'mx keys s', 'mx keys mini')."""
    ft = fold_tr(text)
    if "mx" not in ft:
        return None
    m_master = re.search(r"\bmx\s+master\s+([0-9]+s?)\b", ft)
    if m_master:
        return f"mx master {m_master.group(1)}"
    m_any = re.search(r"\bmx\s+anywhere\s+([0-9]+s?)\b", ft)
    if m_any:
        return f"mx anywhere {m_any.group(1)}"
    if re.search(r"\bmx\s+keys\s+mini\b", ft):
        return "mx keys mini"
    if re.search(r"\bmx\s+keys\s+s\b", ft):
        return "mx keys s"
    if re.search(r"\bmx\s+keys\b", ft):
        return "mx keys"
    if re.search(r"\bmx\s+mechanical\b", ft):
        return "mx mechanical"
    if re.search(r"\bmx\s+vertical\b", ft):
        return "mx vertical"
    return None


def _extract_ps5_edition(text: str) -> tuple[bool, str, str]:
    """PS5 konsol sürümü: (is_ps5, chassis_type['pro'|'slim'|'standard'], drive['digital'|'disc'|''])."""
    ft = fold_tr(text)
    is_ps5 = "playstation 5" in ft or word_match(ft, "ps5")
    if not is_ps5:
        return False, "", ""
    if word_match(ft, "pro") and not word_match(ft, "controller"):
        chassis = "pro"
    elif word_match(ft, "slim"):
        chassis = "slim"
    else:
        chassis = "standard"

    if word_match(ft, "dijital") or word_match(ft, "digital"):
        drive = "digital"
    elif word_match(ft, "diskli") or word_match(ft, "disc") or word_match(ft, "cd"):
        drive = "disc"
    else:
        drive = ""
    return True, chassis, drive


def _informative_tokens(text: str) -> set[str]:
    ft = fold_tr(text)
    raw = re.findall(r"[a-z0-9]+", ft)
    stop = {
        "ve",
        "ile",
        "icin",
        "tl",
        "gb",
        "tb",
        "garantili",
        "turkiye",
        "tr",
        "yeni",
        "siyah",
        "beyaz",
        "gri",
        "mavi",
        "grafit",
        "titanyum",
        "kablosuz",
        "surum",
        "edition",
    }
    return {t for t in raw if len(t) >= 2 and t not in stop}


def score_akakce_candidate(
    amazon_title: str,
    candidate_title: str,
    amazon_price: float | None = None,
    candidate_price: float | None = None,
    category_hint: str = "",
    offer_count: int = 1,
) -> float:
    """
    Akakçe arama sonucunun Amazon ürünüyle birebir aynı ürün olup olmadığını puanlar.
    Kesin uyumsuzluklarda -100.0, uyumlu adaylarda 0..100 arası puan döner (>=45 geçerli eşleşme).
    """
    if not amazon_title or not candidate_title:
        return -100.0

    af = fold_tr(amazon_title)
    cf = fold_tr(candidate_title)

    # 1. Fiyat mantık kontrolü (%25'ten ucuz veya 4 kattan pahalı alakasız aksesuar/paket eleme)
    if amazon_price and amazon_price > 0 and candidate_price and candidate_price > 0:
        if candidate_price < amazon_price * 0.25 or candidate_price > amazon_price * 4.0:
            return -100.0

    # 2. Aksesuar ve Combo/Set uyumsuzluğu kontrolü
    amazon_is_accessory = any(word_match(af, w) for w in _ACCESSORY_WORDS)
    cand_is_accessory = any(word_match(cf, w) for w in _ACCESSORY_WORDS)
    if not amazon_is_accessory and cand_is_accessory:
        return -100.0

    # Tekil ürün (mouse/klavye) ile Combo/Set paketlerinin karışmasını önle
    combo_cues = ("combo", "klavye mouse set", "klavye ve mouse", "seti", "ikili set", "2 li set", "2'li")
    amazon_is_combo = any(word_match(af, w) for w in combo_cues)
    cand_is_combo = any(word_match(cf, w) for w in combo_cues)
    if amazon_is_combo != cand_is_combo:
        return -100.0

    # Standart ürün ile "For Mac" / "For Business" / "Kurumsal" özel sürümlerini ayır
    for special_ed in ("for mac", "for business", "kurumsal"):
        if word_match(cf, special_ed) and not word_match(af, special_ed):
            return -100.0

    # 3. Marka çakışması kontrolü
    a_brand = _extract_brand(af)
    c_brand = _extract_brand(cf)
    if a_brand and c_brand and a_brand != c_brand:
        # Redmi / Poco Xiaomi alt markasıdır, birbirini dışlamasın
        xiaomi_group = {"xiaomi", "redmi", "poco"}
        if not ({a_brand, c_brand} <= xiaomi_group):
            return -100.0

    # 4. Kapasite (256 GB vs 512 GB vs 1 TB) kesin kontrolü
    a_storage = _extract_storage(af)
    c_storage = _extract_storage(cf)
    if a_storage and c_storage and a_storage != c_storage:
        return -100.0

    # 5. iPhone nesil & tier (17 vs 16, Pro Max vs Pro vs Plus vs düz) kesin kontrolü
    a_ip_gen, a_ip_tier = _extract_iphone_signature(af)
    c_ip_gen, c_ip_tier = _extract_iphone_signature(cf)
    if a_ip_gen:
        if not c_ip_gen or a_ip_gen != c_ip_gen:
            return -100.0
        if a_ip_tier != c_ip_tier:
            return -100.0

    # 6. Samsung Galaxy S/A/Z nesil & tier kesin kontrolü
    a_gal_mod, a_gal_tier = _extract_galaxy_signature(af)
    c_gal_mod, c_gal_tier = _extract_galaxy_signature(cf)
    if a_gal_mod:
        if c_gal_mod and a_gal_mod != c_gal_mod:
            return -100.0
        if c_gal_mod and a_gal_tier != c_gal_tier:
            return -100.0

    # 7. Logitech MX model kesin kontrolü (MX Master 4 vs 3S vs 3, MX Keys S vs Mini)
    a_mx = _extract_mx_signature(af)
    c_mx = _extract_mx_signature(cf)
    if a_mx:
        if not c_mx or a_mx != c_mx:
            return -100.0

    # 8. PlayStation 5 sürüm & aksesuar kesin kontrolü
    a_ps5, a_chassis, a_drive = _extract_ps5_edition(af)
    if a_ps5:
        # Amazon konsol iken aday tekil kol/oyun/kulaklık ise reddet
        if any(
            word_match(cf, bad)
            for bad in ("dualsense", "kontrol cihazi", "kulaklik", "pulse 3d", "pulse elite", "vr2", "portal", "ps5 oyun")
        ) and not (word_match(cf, "konsol") or word_match(cf, "slim") or word_match(cf, "1 tb") or word_match(cf, "825 gb")):
            return -100.0
        c_ps5, c_chassis, c_drive = _extract_ps5_edition(cf)
        if not c_ps5:
            return -100.0
        if (a_chassis == "pro") != (c_chassis == "pro"):
            return -100.0
        if a_drive and c_drive and a_drive != c_drive:
            return -100.0

    # 9. Pozitif puanlama (0..100) — Amazon'un uzun pazarlama cümlesi yerine temiz çekirdek sorgu ile kıyasla!
    score = 0.0
    if a_brand and c_brand and a_brand == c_brand:
        score += 20.0

    core_query = build_akakce_query(amazon_title) or amazon_title
    a_toks = _informative_tokens(core_query)
    c_toks = _informative_tokens(cf)
    if a_toks and c_toks:
        inter = a_toks & c_toks
        recall = len(inter) / len(a_toks)
        precision = len(inter) / len(c_toks)
        f1 = (2 * recall * precision / (recall + precision)) if (recall + precision) > 0 else 0.0
        # Çekirdek sorgudaki tüm anahtar kelimeleri kapsaması (recall) katalog eşleşmesinde daha kritiktir
        score += (recall * 30.0) + (f1 * 20.0)

        # Alfasayısal model kodu eşleşmesi (örn: 24g2sp, 3s, s24, mx, g2412f)
        a_codes = {t for t in a_toks if any(ch.isdigit() for ch in t)}
        c_codes = {t for t in c_toks if any(ch.isdigit() for ch in t)}
        if a_codes:
            code_hits = len(a_codes & c_codes) / len(a_codes)
            score += code_hits * 18.0
            if code_hits == 0 and not a_ip_gen and not a_mx:
                score -= 20.0
    else:
        return -100.0

    if a_storage and c_storage and a_storage == c_storage:
        score += 10.0
    elif a_storage and not c_storage:
        score -= 10.0

    if a_mx and c_mx and a_mx == c_mx:
        score += 20.0
    if a_ip_gen and c_ip_gen and a_ip_gen == c_ip_gen and a_ip_tier == c_ip_tier:
        score += 20.0

    # Bluetooth / For Mac gibi sürüm bonusu
    for ed in ("bluetooth", "for mac", "slim", "dijital", "digital", "diskli", "disc"):
        if word_match(af, ed) and word_match(cf, ed):
            score += 5.0

    # Çok mağazalı resmi Akakçe katalog sayfası güven bonusu (tekil dropshipper ilanlarını bastırır)
    if offer_count >= 15:
        score += 15.0
    elif offer_count >= 5:
        score += 11.0
    elif offer_count >= 2:
        score += 6.0
    elif len(candidate_title) > 105:
        # 1 mağazalı ve 105+ karakter kopyala-yapıştır dropshipper ilanına ceza
        score -= 15.0

    return round(min(100.0, max(0.0, score)), 2)


def parse_akakce_search_html(html: str) -> list[dict]:
    """Akakçe arama sonuç listesinden (ul#APL li) aday ürünleri ayrıştırır."""
    soup = BeautifulSoup(html, "lxml")
    candidates: list[dict] = []
    seen_hrefs: set[str] = set()

    items = soup.select("ul#APL > li, ul.pl_v9 > li")
    for li in items:
        a_el = li.select_one("a[title][href]") or li.select_one("a[href]")
        if not a_el:
            continue
        href = (a_el.get("href") or "").strip()
        if not href or href.startswith("#") or "javascript:" in href:
            continue
        if href in seen_hrefs:
            continue

        title = (a_el.get("title") or "").strip()
        if not title:
            h3 = li.select_one("h3.pn_v8, .pn_v8")
            title = h3.get_text(" ", strip=True) if h3 else a_el.get_text(" ", strip=True)
        title = re.sub(r"\s+", " ", title).strip()
        if not title:
            continue

        price_el = li.select_one("span.pt_v9, span.pt_v8, .pt_v9, .pt_v8")
        price_text = price_el.get_text(" ", strip=True) if price_el else ""
        price = parse_tr_price(price_text)

        # "+42 FİYAT" / "30 fiyat" mağaza teklif sayısını çıkar
        offer_count = 1
        card_text = fold_tr(li.get_text(" ", strip=True))
        m_cnt = re.search(r"\+?\s*(\d+)\s*fiyat\b", card_text)
        if m_cnt:
            try:
                offer_count = max(1, int(m_cnt.group(1)))
            except ValueError:
                offer_count = 1

        full_url = href if href.startswith("http") else f"https://www.akakce.com{href}"
        seen_hrefs.add(href)
        candidates.append(
            {
                "title": title,
                "href": href,
                "url": full_url,
                "price": price,
                "offer_count": offer_count,
            }
        )

    return candidates


def parse_akakce_offers_from_html(html: str) -> dict:
    """Akakçe ürün detay sayfasından (ul#PL > li) stoktaki tüm mağaza tekliflerini ayrıştırır."""
    soup = BeautifulSoup(html, "lxml")
    offers: list[dict] = []

    rows = soup.select("ul#PL > li, ul#PL li")
    seen: set[tuple] = set()

    for li in rows:
        li_text_fold = fold_tr(li.get_text(" ", strip=True))
        if not li_text_fold:
            continue
        if "tukendi" in li_text_fold or "stokta yok" in li_text_fold:
            continue

        price_el = li.select_one("span.pt_v8, span.pt_v9, .pt_v8, .pt_v9")
        price = parse_tr_price(price_el.get_text(" ", strip=True) if price_el else "")
        if not price:
            continue

        store = ""
        v_el = li.select_one("span.v_v8, .v_v8")
        if v_el:
            img = v_el.select_one("img[alt]")
            if img and (img.get("alt") or "").strip():
                store = (img.get("alt") or "").strip()
            else:
                store = v_el.get_text(" ", strip=True)
        if not store:
            img_any = li.select_one("img[alt]")
            if img_any and (img_any.get("alt") or "").strip():
                store = (img_any.get("alt") or "").strip()

        store = re.sub(r"\s+", " ", store).strip(" /-|:")
        if not store:
            store = "Mağaza"

        pn_el = li.select_one("span.pn_v8, .pn_v8")
        offer_title = re.sub(r"\s+", " ", pn_el.get_text(" ", strip=True)).strip() if pn_el else ""

        key = (fold_tr(store), round(price, 2))
        if key in seen:
            continue
        seen.add(key)

        offers.append(
            {
                "store": store,
                "price": price,
                "title": offer_title,
            }
        )

    offers.sort(key=lambda x: x["price"])

    akakce_min_price = offers[0]["price"] if offers else None
    akakce_min_store = offers[0]["store"] if offers else ""

    competitor_offers = [o for o in offers if not is_amazon_store(o["store"])]
    competitor_min_price = competitor_offers[0]["price"] if competitor_offers else None
    competitor_min_store = competitor_offers[0]["store"] if competitor_offers else ""

    median_pool = [o["price"] for o in (competitor_offers[:5] if competitor_offers else offers[:5])]
    market_median_price = round(float(statistics.median(median_pool)), 2) if median_pool else None

    return {
        "akakce_min_price": akakce_min_price,
        "akakce_min_store": akakce_min_store,
        "competitor_min_price": competitor_min_price,
        "competitor_min_store": competitor_min_store,
        "market_median_price": market_median_price,
        "offers": offers[:8],
    }


def lookup_akakce_market(
    title: str,
    amazon_price: float | None = None,
    category_hint: str = "",
    session: Any = None,
) -> dict:
    """
    Akakçe'de ürünü arar, en doğru eşleşen ürünün detay sayfasından
    Türkiye'deki tüm rakip mağaza fiyatlarını (Amazon hariç & dahil) çeker.
    """
    base_result = {
        "found": False,
        "blocked": False,
        "query": "",
        "match_score": 0.0,
        "akakce_url": "",
        "akakce_title": "",
        "akakce_min_price": None,
        "akakce_min_store": "",
        "competitor_min_price": None,
        "competitor_min_store": "",
        "market_median_price": None,
        "offers": [],
        "error": "",
    }

    query = build_akakce_query(title)
    if not query:
        base_result["error"] = "Akakçe arama sorgusu oluşturulamadı."
        return base_result

    base_result["query"] = query
    sess = session or create_akakce_session()

    queries_to_try = [query]
    q_words = query.split()
    if len(q_words) > 4:
        shorter = " ".join(q_words[:4])
        if shorter not in queries_to_try:
            queries_to_try.append(shorter)

    best_cand: dict | None = None
    best_score = -100.0

    for q_try in queries_to_try:
        search_url = f"https://www.akakce.com/arama/?q={quote_plus(q_try)}"
        try:
            resp = sess.get(search_url, timeout=16)
            html = resp.text or ""
        except Exception as exc:
            logger.warning("Akakçe arama bağlantı hatası (%s): %s", q_try, exc)
            base_result["error"] = f"Akakçe bağlantı hatası: {exc}"
            continue

        if is_akakce_blocked(html, resp.status_code):
            logger.warning("Akakçe bot doğrulaması / erişim kısıtı (%s, HTTP %s)", q_try, resp.status_code)
            base_result["blocked"] = True
            base_result["error"] = "Akakçe geçici erişim kısıtı döndürdü; güvenli şekilde atlandı."
            return base_result

        candidates = parse_akakce_search_html(html)
        scored_pool: list[tuple[float, dict]] = []
        for cand in candidates[:15]:
            sc = score_akakce_candidate(
                amazon_title=title,
                candidate_title=cand["title"],
                amazon_price=amazon_price,
                candidate_price=cand.get("price"),
                category_hint=category_hint,
                offer_count=int(cand.get("offer_count") or 1),
            )
            if sc >= 45.0:
                scored_pool.append((sc, cand))

        if scored_pool:
            # Çok mağazalı kanonik katalog adayları varsa fahiş fiyatlı tekil ilanları ele
            multi_priced = [c["price"] for _, c in scored_pool if (c.get("offer_count") or 1) >= 2 and c.get("price")]
            if multi_priced:
                floor_price = min(multi_priced)
                filtered = [
                    (sc, c)
                    for sc, c in scored_pool
                    if (c.get("offer_count") or 1) >= 2
                    or not c.get("price")
                    or c["price"] <= floor_price * 1.75
                ]
                if filtered:
                    scored_pool = filtered

            top_sc = max(sc for sc, _ in scored_pool)
            # En yüksek puana yakın (10 puan içinde) adaylar arasından en çok mağazalı / en ucuz kanonik sayfayı seç
            near_top = [(sc, c) for sc, c in scored_pool if sc >= top_sc - 10.0]
            near_top.sort(
                key=lambda item: (
                    0 if (item[1].get("offer_count") or 1) >= 3 else 1,
                    item[1].get("price") if item[1].get("price") is not None else 9e9,
                    -item[0],
                    -(item[1].get("offer_count") or 1),
                )
            )
            cand_sc, cand_best = near_top[0]
            if cand_sc > best_score or best_cand is None:
                best_score = cand_sc
                best_cand = cand_best

        if best_cand and best_score >= 45.0:
            base_result["query"] = q_try
            break

    if not best_cand or best_score < 45.0:
        base_result["error"] = "Akakçe'de eşleşen güvenilir ürün bulunamadı."
        return base_result

    base_result["found"] = True
    base_result["match_score"] = best_score
    base_result["akakce_url"] = best_cand["url"]
    base_result["akakce_title"] = best_cand["title"]

    # Detay sayfasından tüm mağaza tekliflerini çek
    detail_parsed: dict | None = None
    try:
        d_resp = sess.get(best_cand["url"], timeout=16)
        d_html = d_resp.text or ""
        if is_akakce_blocked(d_html, d_resp.status_code):
            logger.warning("Akakçe ürün detay sayfası kısıtlandı (%s)", best_cand["url"])
        else:
            parsed = parse_akakce_offers_from_html(d_html)
            if parsed["offers"]:
                detail_parsed = parsed
    except Exception as exc:
        logger.warning("Akakçe detay sayfası okunamadı (%s): %s", best_cand["url"], exc)

    if detail_parsed and detail_parsed["offers"]:
        base_result["akakce_min_price"] = detail_parsed["akakce_min_price"]
        base_result["akakce_min_store"] = detail_parsed["akakce_min_store"]
        base_result["competitor_min_price"] = detail_parsed["competitor_min_price"]
        base_result["competitor_min_store"] = detail_parsed["competitor_min_store"]
        base_result["market_median_price"] = detail_parsed["market_median_price"]
        base_result["offers"] = detail_parsed["offers"]
    elif best_cand.get("price"):
        # Fallback: Arama kartındaki en düşük fiyat
        base_result["akakce_min_price"] = best_cand["price"]
        base_result["akakce_min_store"] = "Akakçe En Ucuz"
        base_result["market_median_price"] = best_cand["price"]
        base_result["offers"] = [
            {
                "store": "Akakçe En Ucuz",
                "price": best_cand["price"],
                "title": best_cand["title"],
            }
        ]

    return base_result
