"""Kapsamlı birim ve entegrasyon testleri (gerçek Telegram'a mesaj atmadan, geçici SQLite ile)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import config
from app import create_app
from database import Database
from engine.arbiter import evaluate_deal
from engine.scanner import ScannerService
from engine.telegram_bot import format_deal_message, handle_command, parse_telegram_command
from scrapers import parse_tr_price
from scrapers.akakce_scraper import (
    build_akakce_query,
    parse_akakce_offers_from_html,
    score_akakce_candidate,
)
from scrapers.amazon_scraper import (
    clean_seller_name,
    extract_asin,
    is_amazon_blocked,
    parse_aod_offers_html,
    parse_product_page_html,
    validate_product_against_rule,
)


def _rule_by_id(rule_id: str) -> dict:
    for r in config.SEED_RULES:
        if r["id"] == rule_id:
            return r
    raise KeyError(rule_id)


# ======================================================================
# 1. ASIN Çıkarıcı & Türkçe Fiyat / Satıcı Yardımcıları
# ======================================================================
class TestAsinAndParsing:
    def test_extract_asin_formats(self):
        assert extract_asin("https://www.amazon.com.tr/Logitech-MX-Master-4/dp/B0FHHV6CQK/ref=sr_1_1") == "B0FHHV6CQK"
        assert extract_asin("https://www.amazon.com.tr/gp/product/B0FHHSHJ5L?th=1") == "B0FHHSHJ5L"
        assert extract_asin("https://m.amazon.com.tr/gp/aw/d/B07W6JN5BK") == "B07W6JN5BK"
        assert extract_asin("b07w6jn5bk") == "B07W6JN5BK"
        assert extract_asin("https://www.amazon.com.tr/dp/B0FHHV6CQK") == "B0FHHV6CQK"
        assert extract_asin("https://www.google.com/search?q=iphone") is None

    def test_extract_asin_short_link_redirect(self):
        fake_sess = SimpleNamespace(
            get=lambda url, allow_redirects=True, timeout=12: SimpleNamespace(
                url="https://www.amazon.com.tr/dp/B0FHHV6CQK?ref_=cm_sw_r"
            )
        )
        assert extract_asin("https://amzn.eu/d/0ab12cd", session=fake_sess) == "B0FHHV6CQK"

    def test_parse_tr_price(self):
        assert parse_tr_price("5.048,96 TL") == 5048.96
        assert parse_tr_price("119.999 TL") == 119999.0
        assert parse_tr_price("119.999,00\xa0TL") == 119999.0
        assert parse_tr_price("27.500") == 27500.0
        assert parse_tr_price("4200.50") == 4200.5
        assert parse_tr_price("3.599,90") == 3599.9
        assert parse_tr_price("0,00 TL") is None
        assert parse_tr_price("Stokta yok") is None

    def test_clean_seller_name(self):
        assert clean_seller_name("Satıcı VATAN BİLGİSAYAR VATAN BİLGİSAYAR") == "VATAN BİLGİSAYAR"
        assert clean_seller_name("Amazon.com.tr tarafından satılır ve gönderilir.") == "Amazon.com.tr"
        assert clean_seller_name("Satıcı Amazon Depo Amazon Depo") == "Amazon Depo"

    def test_amazon_product_html_ignores_related_sponsored_prices(self):
        html = """
        <html><body>
            <span id="productTitle">Logitech MX Master 4 Kablosuz Mouse</span>
            <div id="wayfinding-breadcrumbs_feature_div">
                <a class="a-link-normal">Bilgisayar</a>
                <a class="a-link-normal">Klavye ve Fareler</a>
            </div>
            <div id="corePriceDisplay_desktop_feature_div">
                <span class="a-price priceToPay"><span class="a-offscreen">5.048,96 TL</span></span>
                <span class="basisPrice"><span class="a-offscreen">5.999,00 TL</span></span>
            </div>
            <div id="tabular-buybox">
                <div class="tabular-buybox-text" tabular-attribute-name="Satıcı">Amazon.com.tr</div>
            </div>
            <div id="availability">Stokta var.</div>
            <div id="sims-consolidated">
                <span class="a-price"><span class="a-offscreen">199,90 TL</span></span>
            </div>
        </body></html>
        """
        parsed = parse_product_page_html(html, "B0FHHV6CQK")
        assert parsed["price"] == 5048.96
        assert parsed["orig_price"] == 5999.0
        assert parsed["seller"] == "Amazon.com.tr"
        assert parsed["in_stock"] is True
        assert parsed["breadcrumbs"] == ["Bilgisayar", "Klavye ve Fareler"]

    def test_aod_offers_html_separates_new_and_depo(self):
        html = """
        <html><body>
            <div id="aod-pinned-offer">
                <div id="aod-offer-heading">Yeni</div>
                <span class="a-price"><span class="a-offscreen">32.999,00 TL</span></span>
                <div id="aod-offer-soldBy"><a>Amazon.com.tr</a></div>
            </div>
            <div id="aod-offer">
                <div id="aod-offer-heading">İkinci El - Çok İyi</div>
                <span class="a-price"><span class="a-offscreen">25.499,00 TL</span></span>
                <div id="aod-offer-soldBy"><a>Amazon Depo</a></div>
            </div>
        </body></html>
        """
        aod = parse_aod_offers_html(html)
        assert aod["best_new"]["price"] == 32999.0
        assert aod["best_new"]["seller"] == "Amazon.com.tr"
        assert aod["best_depo"]["price"] == 25499.0
        assert aod["best_depo"]["seller"] == "Amazon Depo"
        assert aod["best_depo"]["is_amazon_depo"] is True

    def test_amazon_block_detection(self):
        assert is_amazon_blocked("<html>validateCaptcha</html>", 200) is True
        assert is_amazon_blocked("<html>normal</html>", 503) is True
        assert is_amazon_blocked("<html><span id='productTitle'>OK</span></html>", 200) is False

    def test_fetch_product_page_flags_empty_shell_as_blocked(self):
        from scrapers.amazon_scraper import fetch_product_page

        fake_sess = SimpleNamespace(
            get=lambda url, timeout=18: SimpleNamespace(
                status_code=200,
                text="<html><head><title>Amazon.com.tr</title></head><body><div>Boş kabuk</div></body></html>",
            )
        )
        res = fetch_product_page(fake_sess, "B0FHHV6CQK")
        assert res["ok"] is False
        assert res["blocked"] is True


# ======================================================================
# 2. Akıllı Fırsat Hakemi (engine/arbiter.py)
# ======================================================================
class TestSmartArbiter:
    def test_rejects_small_fluctuation_50_to_300_tl(self):
        d = evaluate_deal(
            amazon_price=4850.0,
            in_stock=True,
            competitor_min_price=5050.0,
            competitor_min_store="Hepsiburada",
            seller="Amazon.com.tr",
            source_type="manual",
        )
        assert d.should_notify is False
        assert d.rejection_code == "SMALL_FLUCTUATION"
        assert d.market_diff_tl == 200.0

    def test_rejects_fake_discount_above_market(self):
        d = evaluate_deal(
            amazon_price=5400.0,
            in_stock=True,
            competitor_min_price=4999.0,
            competitor_min_store="Trendyol",
            seller="Amazon.com.tr",
            source_type="manual",
        )
        assert d.should_notify is False
        assert d.rejection_code == "FAKE_DISCOUNT_ABOVE_MARKET"
        assert d.deal_score <= 34
        assert "Piyasadan Pahalı" in d.deal_verdict

    def test_approves_real_below_market_deal(self):
        d = evaluate_deal(
            amazon_price=4300.0,
            in_stock=True,
            competitor_min_price=5050.0,
            competitor_min_store="Vatan Bilgisayar",
            seller="Amazon.com.tr",
            min_discount_tl=400.0,
            min_discount_pct=5.0,
            source_type="manual",
        )
        assert d.should_notify is True
        assert d.alert_type == "market_deal"
        assert d.market_diff_tl == 750.0
        assert d.deal_score >= 70

    def test_price_error_alarm(self):
        # %30 piyasa altı ve 1.500 TL fark -> Acil Fiyat Hatası
        d = evaluate_deal(
            amazon_price=3500.0,
            in_stock=True,
            competitor_min_price=5000.0,
            competitor_min_store="Hepsiburada",
            seller="Amazon.com.tr",
            source_type="manual",
        )
        assert d.should_notify is True
        assert d.is_price_error is True
        assert d.alert_type == "price_error"
        assert d.deal_score >= 92

    def test_phone_rule_above_50k_threshold(self):
        # 50.000 TL üstünde 4.500 TL indirim -> RED
        d_reject = evaluate_deal(
            amazon_price=55500.0,
            in_stock=True,
            competitor_min_price=60000.0,
            competitor_min_store="MediaMarkt",
            seller="Amazon.com.tr",
            is_phone_rule=True,
            min_discount_tl=2000.0,
            min_discount_pct=4.0,
            source_type="search",
        )
        assert d_reject.should_notify is False
        assert d_reject.rejection_code == "PHONE_THRESHOLD_NOT_MET"

        # 50.000 TL üstünde 5.500 TL indirim -> ONAY
        d_ok = evaluate_deal(
            amazon_price=54500.0,
            in_stock=True,
            competitor_min_price=60000.0,
            competitor_min_store="MediaMarkt",
            seller="Amazon.com.tr",
            is_phone_rule=True,
            min_discount_tl=2000.0,
            min_discount_pct=4.0,
            source_type="search",
        )
        assert d_ok.should_notify is True
        assert d_ok.alert_type == "market_deal"

    def test_phone_rule_below_50k_threshold(self):
        # 50.000 TL altında 1.500 TL indirim -> RED
        d_reject = evaluate_deal(
            amazon_price=33500.0,
            in_stock=True,
            competitor_min_price=35000.0,
            competitor_min_store="Teknosa",
            seller="Amazon.com.tr",
            is_phone_rule=True,
            min_discount_tl=2000.0,
            min_discount_pct=4.0,
            source_type="search",
        )
        assert d_reject.should_notify is False
        assert d_reject.rejection_code == "PHONE_THRESHOLD_NOT_MET"

        # 50.000 TL altında 2.500 TL indirim -> ONAY
        d_ok = evaluate_deal(
            amazon_price=32500.0,
            in_stock=True,
            competitor_min_price=35000.0,
            competitor_min_store="Teknosa",
            seller="Amazon.com.tr",
            is_phone_rule=True,
            min_discount_tl=2000.0,
            min_discount_pct=4.0,
            source_type="search",
        )
        assert d_ok.should_notify is True

    def test_cooldown_24h_and_deeper_drop_retrigger(self):
        # 4 saat önce 4.400 TL ile bildirildi, şimdi tekrar 4.350 TL (sadece 50 TL daha ucuz) -> ENGEL
        d_blocked = evaluate_deal(
            amazon_price=4350.0,
            in_stock=True,
            competitor_min_price=5200.0,
            competitor_min_store="Hepsiburada",
            seller="Amazon.com.tr",
            last_notified_price=4400.0,
            hours_since_last_notification=4.0,
            source_type="manual",
        )
        assert d_blocked.should_notify is False
        assert d_blocked.rejection_code == "COOLDOWN_24H"

        # 4 saat önce 4.400 TL ile bildirildi, şimdi 3.800 TL (600 TL ve %13.6 daha derin) -> ONAY!
        d_deeper = evaluate_deal(
            amazon_price=3800.0,
            in_stock=True,
            competitor_min_price=5200.0,
            competitor_min_store="Hepsiburada",
            seller="Amazon.com.tr",
            last_notified_price=4400.0,
            hours_since_last_notification=4.0,
            source_type="manual",
        )
        assert d_deeper.should_notify is True

    def test_out_of_stock(self):
        d = evaluate_deal(amazon_price=4000.0, in_stock=False, competitor_min_price=5000.0)
        assert d.should_notify is False
        assert d.rejection_code == "OUT_OF_STOCK"
        assert d.deal_score == 0


# ======================================================================
# 3. Stage-2 Kategori & Anti-Aksesuar Doğrulaması
# ======================================================================
class TestStage2Validation:
    def test_ps5_rejects_games_controllers_headsets_and_over_budget(self):
        rule = _rule_by_id("rule_ps5")

        # Oyunlar kesinlikle elenir
        ok_fc, code_fc, _ = validate_product_against_rule(
            {
                "title": "EA Sports FC 25 Standart Sürüm PS5 Oyun",
                "price": 2499.0,
                "in_stock": True,
                "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Oyunlar"],
            },
            rule,
        )
        assert ok_fc is False
        assert code_fc == "WRONG_CATEGORY_ACCESSORY"

        ok_sp, code_sp, _ = validate_product_against_rule(
            {
                "title": "Marvel's Spider-Man 2 PS5",
                "price": 2799.0,
                "in_stock": True,
                "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Oyunlar"],
            },
            rule,
        )
        assert ok_sp is False
        assert code_sp == "WRONG_CATEGORY_ACCESSORY"

        # DualSense kontrol cihazı elenir (fiyatı yüksek olsa bile!)
        ok_ds, code_ds, _ = validate_product_against_rule(
            {
                "title": "Sony PlayStation 5 DualSense Kablosuz Kontrol Cihazı - Beyaz",
                "price": 18500.0,
                "in_stock": True,
                "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Kontrol Cihazları"],
            },
            rule,
        )
        assert ok_ds is False
        assert code_ds == "WRONG_CATEGORY_ACCESSORY"

        # Kulaklık elenir
        ok_hd, code_hd, _ = validate_product_against_rule(
            {
                "title": "Sony PlayStation 5 Pulse 3D Kablosuz Kulaklık",
                "price": 18000.0,
                "in_stock": True,
                "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Kulaklıklar"],
            },
            rule,
        )
        assert ok_hd is False
        assert code_hd == "WRONG_CATEGORY_ACCESSORY"

        # Gerçek PS5 Slim 27.500 TL -> ONAYLANIR
        ok_real, _, _ = validate_product_against_rule(
            {
                "title": "Sony PlayStation 5 Slim 1 TB Dijital Sürüm Oyun Konsolu",
                "price": 27500.0,
                "in_stock": True,
                "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Konsollar"],
            },
            rule,
        )
        assert ok_real is True

        # Gerçek PS5 Konsol + DualSense Bundle 28.500 TL -> ONAYLANIR
        ok_bundle, _, _ = validate_product_against_rule(
            {
                "title": "Sony PlayStation 5 Slim 1 TB Oyun Konsolu + DualSense Bundle",
                "price": 28500.0,
                "in_stock": True,
                "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Konsollar"],
            },
            rule,
        )
        assert ok_bundle is True

        # 35.000 TL PS5 -> Bütçe üstü elenir
        ok_over, code_over, _ = validate_product_against_rule(
            {
                "title": "Sony PlayStation 5 Slim 1 TB Diskli Sürüm Oyun Konsolu",
                "price": 35000.0,
                "in_stock": True,
                "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Konsollar"],
            },
            rule,
        )
        assert ok_over is False
        assert code_over == "PRICE_OUT_OF_RANGE"

    def test_monitor_23_plus_rule(self):
        rule = _rule_by_id("rule_monitor_23")

        # 21.5" monitör elenir
        ok_small, code_small, _ = validate_product_against_rule(
            {
                "title": 'Acer EK221Q 21.5" 100Hz Full HD Monitör',
                "price": 3199.0,
                "in_stock": True,
                "breadcrumbs": ["Bilgisayar", "Monitörler"],
            },
            rule,
        )
        assert ok_small is False
        assert code_small == "WRONG_CATEGORY_ACCESSORY"

        # Monitör kolu elenir
        ok_arm, code_arm, _ = validate_product_against_rule(
            {
                "title": "North Bayou F80 24 İnç Monitör Kolu Amortisörlü VESA Stand",
                "price": 2150.0,
                "in_stock": True,
                "breadcrumbs": ["Bilgisayar", "Monitör Askıları ve Standları"],
            },
            rule,
        )
        assert ok_arm is False
        assert code_arm == "WRONG_CATEGORY_ACCESSORY"

        # 24" 3.599 TL ofis monitörü onaylanır
        ok_good, _, _ = validate_product_against_rule(
            {
                "title": 'MSI PRO MP243X 23.8" 100Hz IPS Full HD Ofis Monitörü',
                "price": 3599.0,
                "in_stock": True,
                "breadcrumbs": ["Bilgisayar", "Monitörler"],
            },
            rule,
        )
        assert ok_good is True

    def test_iphone_and_depo_phone_rules(self):
        rule_ip = _rule_by_id("rule_iphone")
        rule_depo = _rule_by_id("rule_depo_phones")

        # iPhone kılıf elenir
        ok_case, code_case, _ = validate_product_against_rule(
            {
                "title": "Spigen Apple iPhone 16 Pro Max MagSafe Kılıf",
                "price": 24000.0,
                "in_stock": True,
                "breadcrumbs": ["Elektronik", "Cep Telefonları ve Aksesuarları", "Kılıflar"],
            },
            rule_ip,
        )
        assert ok_case is False
        assert code_case == "WRONG_CATEGORY_ACCESSORY"

        # Oyun kolu elenir
        ok_pad, code_pad, _ = validate_product_against_rule(
            {
                "title": "Backbone One iPhone Oyun Kolu Controller",
                "price": 25000.0,
                "in_stock": True,
                "breadcrumbs": ["Elektronik", "Oyun Aksesuarları"],
            },
            rule_ip,
        )
        assert ok_pad is False
        assert code_pad == "WRONG_CATEGORY_ACCESSORY"

        # Gerçek iPhone ('Cep Telefonları ve Aksesuarları > Cep Telefonları' breadcrumb'ıyla!) onaylanır
        ok_ip, _, _ = validate_product_against_rule(
            {
                "title": "Apple iPhone 16 128 GB - Siyah",
                "price": 56999.0,
                "in_stock": True,
                "breadcrumbs": ["Elektronik", "Cep Telefonları ve Aksesuarları", "Cep Telefonları"],
            },
            rule_ip,
        )
        assert ok_ip is True

        # Amazon Depo gerçek telefon onaylanır
        ok_depo, _, _ = validate_product_against_rule(
            {
                "title": "Samsung Galaxy S24 256 GB Akıllı Telefon",
                "price": 24500.0,
                "in_stock": True,
                "seller": "Amazon Depo",
                "condition_label": "Amazon Depo - İkinci El - Çok İyi",
                "is_depo_verified": True,
                "breadcrumbs": ["Elektronik", "Cep Telefonları ve Aksesuarları", "Cep Telefonları"],
            },
            rule_depo,
            require_depo_offer=True,
        )
        assert ok_depo is True


# ======================================================================
# 4. Akakçe Sorgu Temizleyici, Eşleştirme Puanlayıcı ve Teklif Ayrıştırıcı
# ======================================================================
class TestAkakceMatcher:
    def test_build_akakce_query(self):
        q1 = build_akakce_query("Apple iPhone 17 Pro Max 256 GB - Çöl Titanyum (Türkiye Garantili)")
        assert "Apple" in q1 and "iPhone" in q1 and "17" in q1 and "256" in q1
        assert "Garantili" not in q1 and "Titanyum" not in q1

        q2 = build_akakce_query("Logitech MX Master 4 Dokunsal Kablosuz Mouse, Grafit")
        assert "Logitech" in q2 and "MX" in q2 and "Master" in q2 and "4" in q2
        assert "Dokunsal" not in q2

    def test_score_akakce_candidate_precision(self):
        # iPhone 17 Pro Max 256 GB vs 256 GB -> YÜKSEK PUAN
        sc_match = score_akakce_candidate(
            "Apple iPhone 17 Pro Max 256 GB - Siyah",
            "iPhone 17 Pro Max 256 GB",
            amazon_price=110000.0,
            candidate_price=118000.0,
        )
        assert sc_match >= 65.0

        # iPhone 17 Pro Max 256 GB vs 512 GB -> RED
        sc_cap = score_akakce_candidate(
            "Apple iPhone 17 Pro Max 256 GB",
            "iPhone 17 Pro Max 512 GB",
            amazon_price=110000.0,
            candidate_price=135000.0,
        )
        assert sc_cap < 0

        # iPhone 17 Pro Max vs iPhone 16 Pro Max -> RED
        sc_gen = score_akakce_candidate(
            "Apple iPhone 17 Pro Max 256 GB",
            "iPhone 16 Pro Max 256 GB",
            amazon_price=110000.0,
            candidate_price=95000.0,
        )
        assert sc_gen < 0

        # Logitech MX Master 3S vs Logitech MX Master 4 -> RED
        sc_mx_diff = score_akakce_candidate(
            "Logitech MX Master 3S Bluetooth Edition Kablosuz Mouse",
            "Logitech MX Master 4 Kablosuz Mouse",
            amazon_price=4200.0,
            candidate_price=5500.0,
        )
        assert sc_mx_diff < 0

        # Logitech MX Master 3S vs MX Master 3S -> ONAY
        sc_mx_same = score_akakce_candidate(
            "Logitech MX Master 3S Bluetooth Edition Kablosuz Mouse",
            "Logitech MX Master 3S Siyah Kablosuz Optik Mouse",
            amazon_price=4200.0,
            candidate_price=4650.0,
        )
        assert sc_mx_same >= 60.0

    def test_parse_akakce_offers_separates_amazon_and_competitors(self):
        html = """
        <html><body>
            <ul id="PL">
                <li>
                    <span class="v_v8"><img alt="Amazon Türkiye" /></span>
                    <span class="pt_v8">4.399,00 TL</span>
                    <span class="pn_v8">Logitech MX Master 3S</span>
                </li>
                <li>
                    <span class="v_v8"><img alt="Hepsiburada" /></span>
                    <span class="pt_v8">4.950,00 TL</span>
                    <span class="pn_v8">Logitech MX Master 3S</span>
                </li>
                <li>
                    <span class="v_v8"><img alt="Trendyol" /></span>
                    <span class="pt_v8">5.100,00 TL</span>
                    <span class="pn_v8">Logitech MX Master 3S</span>
                </li>
                <li>
                    <span class="v_v8"><img alt="N11" /></span>
                    <span class="pt_v8">3.900,00 TL</span>
                    <span class="pn_v8">Tükendi</span>
                </li>
            </ul>
        </body></html>
        """
        parsed = parse_akakce_offers_from_html(html)
        assert parsed["akakce_min_price"] == 4399.0
        assert parsed["akakce_min_store"] == "Amazon Türkiye"
        assert parsed["competitor_min_price"] == 4950.0
        assert parsed["competitor_min_store"] == "Hepsiburada"
        assert parsed["market_median_price"] == 5025.0
        assert len(parsed["offers"]) == 3  # Tükendi atlandı


# ======================================================================
# 5. FastAPI Endpoint Entegrasyon Testleri
# ======================================================================
@pytest.fixture()
def api_client(tmp_path: Path):
    db_file = tmp_path / "test_akilli_takip.db"
    test_app = create_app(db_path=db_file, enable_background_loops=False)
    with TestClient(test_app) as client:
        yield client, test_app


class TestFastApiEndpoints:
    def test_status_and_seed_data(self, api_client):
        client, _ = api_client
        r = client.get("/api/status")
        assert r.status_code == 200
        data = r.json()
        assert data["bot_running"] is True
        assert data["is_muted"] is False
        assert data["active_products_count"] == 3
        assert data["active_rules_count"] == 4
        assert data["telegram_bot_username"] == "@AliAmazonTakip_bot"
        assert data["telegram_group_name"] == "Amazon İndirim Gravity"
        assert data["scan_interval_seconds"] == 300

    def test_products_crud_inline_target_and_history(self, api_client):
        client, _ = api_client

        # Seed listesi
        res = client.get("/api/products")
        assert res.status_code == 200
        assert len(res.json()["products"]) == 3

        # Mock Amazon + Akakçe ile yeni ürün ekle
        mock_amz = {
            "ok": True,
            "blocked": False,
            "asin": "B0TEST1234",
            "url": "https://www.amazon.com.tr/dp/B0TEST1234",
            "title": "Test Sony PlayStation 5 Slim 1 TB Dijital Sürüm Oyun Konsolu",
            "price": 24999.0,
            "orig_price": 28999.0,
            "seller": "Amazon.com.tr",
            "in_stock": True,
            "condition_label": "Yeni",
            "image_url": "https://example.com/ps5.jpg",
            "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Konsollar"],
            "breadcrumbs_text": "Video Oyun ve Konsol > PlayStation 5 > Konsollar",
            "is_depo_verified": False,
            "error": "",
        }
        mock_ak = {
            "found": True,
            "blocked": False,
            "query": "Sony PlayStation 5 Slim 1 TB Dijital",
            "match_score": 92.0,
            "akakce_url": "https://www.akakce.com/oyun-konsolu/ps5-slim.html",
            "akakce_title": "Sony PS5 Slim 1 TB Dijital",
            "akakce_min_price": 24999.0,
            "akakce_min_store": "Amazon Türkiye",
            "competitor_min_price": 27999.0,
            "competitor_min_store": "Hepsiburada",
            "market_median_price": 28500.0,
            "offers": [
                {"store": "Amazon Türkiye", "price": 24999.0, "title": "PS5 Slim"},
                {"store": "Hepsiburada", "price": 27999.0, "title": "PS5 Slim"},
            ],
            "error": "",
        }

        with (
            patch("scrapers.amazon_scraper.create_session", return_value=None),
            patch("scrapers.amazon_scraper.fetch_product_page", return_value=mock_amz),
            patch("scrapers.akakce_scraper.create_akakce_session", return_value=None),
            patch("scrapers.akakce_scraper.lookup_akakce_market", return_value=mock_ak),
        ):
            r_add = client.post(
                "/api/products",
                json={
                    "url": "https://www.amazon.com.tr/dp/B0TEST1234",
                    "target_price": 22000.0,
                    "category_tag": "Konsol",
                },
            )
        assert r_add.status_code == 200
        added = r_add.json()["product"]
        pid = added["id"]
        assert added["asin"] == "B0TEST1234"
        assert added["current_amazon_price"] == 24999.0
        assert added["lowest_seen_price"] == 24999.0
        assert added["akakce_competitor_min_price"] == 27999.0
        score_before = added["deal_score"]

        # Inline target_price güncellemesi -> 26000 yapınca hedef tuttuğu için puan artmalı & karar güncellenmeli!
        r_patch = client.patch(f"/api/products/{pid}", json={"target_price": 26000.0})
        assert r_patch.status_code == 200
        patched = r_patch.json()["product"]
        assert patched["target_price"] == 26000.0
        assert patched["deal_score"] > score_before
        assert "Hedef" in patched["deal_verdict"]

        # Fiyat geçmişi
        r_hist = client.get(f"/api/products/{pid}/history")
        assert r_hist.status_code == 200
        assert len(r_hist.json()["history"]) == 1
        assert r_hist.json()["history"][0]["amazon_price"] == 24999.0

        # Silme
        r_del = client.delete(f"/api/products/{pid}")
        assert r_del.status_code == 200
        assert client.get(f"/api/products/{pid}/history").status_code == 404

    def test_rules_crud_and_bot_controls(self, api_client):
        client, test_app = api_client

        # Kuralları listele
        r_list = client.get("/api/rules")
        assert r_list.status_code == 200
        assert len(r_list.json()["rules"]) == 4

        # Yeni kural ekle
        r_create = client.post(
            "/api/rules",
            json={
                "name": "Test SSD Kuralları",
                "rule_type": "search",
                "keyword": "nvme ssd 2tb",
                "min_price": 2500.0,
                "max_price": 6000.0,
                "min_discount_pct": 8.0,
                "min_discount_tl": 500.0,
                "must_include_words": ["ssd"],
                "exclude_words": ["kutu", "adaptör"],
            },
        )
        assert r_create.status_code == 200
        new_rule = r_create.json()["rule"]
        rid = new_rule["id"]

        # Kuralı güncelle
        r_upd = client.put(f"/api/rules/{rid}", json={"max_price": 5500.0, "is_active": False})
        assert r_upd.status_code == 200
        assert r_upd.json()["rule"]["max_price"] == 5500.0
        assert r_upd.json()["rule"]["is_active"] is False

        # Kuralı sil
        assert client.delete(f"/api/rules/{rid}").status_code == 200

        # Mute / Resume / Settings
        assert client.post("/api/bot/mute").json() == {"ok": True, "is_muted": True}
        assert client.get("/api/status").json()["is_muted"] is True
        assert client.post("/api/bot/resume").json() == {"ok": True, "is_muted": False}
        assert client.patch("/api/bot/settings", json={"scan_interval_seconds": 600}).json() == {
            "ok": True,
            "scan_interval_seconds": 600,
        }

        # Rejected ve Notifications uç noktaları
        db: Database = test_app.state.db
        db.add_rejected_deal(
            asin="B0FAKE0001",
            product_name="Sahte İndirimli Ürün",
            reason_code="FAKE_DISCOUNT_ABOVE_MARKET",
            reason_detail="Piyasadan 400 TL pahalı.",
            amazon_price=5400.0,
            market_ref_price=5000.0,
            market_store="Hepsiburada",
        )
        db.add_notification(
            asin="B0DEAL0001",
            product_name="Gerçek Fırsat Ürünü",
            alert_type="market_deal",
            amazon_price=4000.0,
            market_ref_price=4800.0,
            market_store="Trendyol",
            savings_tl=800.0,
            savings_pct=16.67,
            deal_score=88,
            sent_to_telegram=True,
        )

        r_rej = client.get("/api/rejected")
        assert r_rej.status_code == 200
        assert r_rej.json()["stats"]["total"] == 1
        assert r_rej.json()["stats"]["by_reason"]["FAKE_DISCOUNT_ABOVE_MARKET"] == 1

        r_not = client.get("/api/notifications")
        assert r_not.status_code == 200
        assert len(r_not.json()["notifications"]) == 1


# ======================================================================
# 6. Telegram Komut Ayrıştırıcı & Uzaktan Kontrol Testleri
# ======================================================================
class TestTelegramCommands:
    def test_parse_telegram_command(self):
        assert parse_telegram_command("/durum@AliAmazonTakip_bot") == ("/durum", "")
        assert parse_telegram_command("/ekle https://www.amazon.com.tr/dp/B0FHHV6CQK 4800") == (
            "/ekle",
            "https://www.amazon.com.tr/dp/B0FHHV6CQK 4800",
        )
        assert parse_telegram_command("/SUSTUR") == ("/sustur", "")
        assert parse_telegram_command("normal sohbet mesajı") == ("", "")

    def test_handle_commands_end_to_end(self, tmp_path: Path):
        db = Database(db_path=tmp_path / "tg_test.db")
        scanner = ScannerService(db=db)

        # /sustur ve /devam
        r_mute = handle_command("/sustur", "", db, scanner)
        assert "susturuldu" in r_mute.lower()
        assert db.get_state("is_muted") == "1"

        r_res = handle_command("/devam", "", db, scanner)
        assert "tekrar açıldı" in r_res.lower()
        assert db.get_state("is_muted") == "0"

        # /durum ve /liste
        r_status = handle_command("/durum", "", db, scanner)
        assert "Bot Canlı Durum Özeti" in r_status
        assert "3 ürün" in r_status

        r_list = handle_command("/liste", "", db, scanner)
        assert "Logitech MX Master 4" in r_list

        # /ekle (mocklanmış scraper ile)
        mock_amz = {
            "ok": True,
            "blocked": False,
            "asin": "B0NEWITEM1",
            "url": "https://www.amazon.com.tr/dp/B0NEWITEM1",
            "title": "Apple AirPods Pro 2. Nesil",
            "price": 8499.0,
            "orig_price": 9999.0,
            "seller": "Amazon.com.tr",
            "in_stock": True,
            "condition_label": "Yeni",
            "image_url": "",
            "breadcrumbs": ["Elektronik", "Kulaklıklar"],
            "breadcrumbs_text": "Elektronik > Kulaklıklar",
            "is_depo_verified": False,
            "error": "",
        }
        mock_ak = {
            "found": True,
            "blocked": False,
            "query": "Apple AirPods Pro 2",
            "match_score": 88.0,
            "akakce_url": "https://www.akakce.com/airpods-pro-2.html",
            "akakce_title": "Apple AirPods Pro 2",
            "akakce_min_price": 8499.0,
            "akakce_min_store": "Amazon Türkiye",
            "competitor_min_price": 9499.0,
            "competitor_min_store": "Hepsiburada",
            "market_median_price": 9650.0,
            "offers": [],
            "error": "",
        }

        with (
            patch("scrapers.amazon_scraper.create_session", return_value=None),
            patch("scrapers.amazon_scraper.fetch_product_page", return_value=mock_amz),
            patch("scrapers.akakce_scraper.create_akakce_session", return_value=None),
            patch("scrapers.akakce_scraper.lookup_akakce_market", return_value=mock_ak),
        ):
            r_add = handle_command("/ekle", "https://www.amazon.com.tr/dp/B0NEWITEM1 8500", db, scanner)
        assert "Eklendi" in r_add
        assert "8.499,00 TL" in r_add
        assert "Hepsiburada" in r_add
        saved = db.get_product_by_asin("B0NEWITEM1")
        assert saved is not None
        assert saved["target_price"] == 8500.0

    def test_format_deal_message_price_error(self):
        decision = evaluate_deal(
            amazon_price=3000.0,
            in_stock=True,
            competitor_min_price=5000.0,
            competitor_min_store="Vatan Bilgisayar",
            seller="Amazon.com.tr",
        )
        msg = format_deal_message(
            {
                "name": "Logitech MX Master 4 <Özel & Yeni>",
                "asin": "B0FHHV6CQK",
                "url": "https://www.amazon.com.tr/dp/B0FHHV6CQK",
                "akakce_url": "https://www.akakce.com/mouse/mx-master-4.html",
                "current_amazon_price": 3000.0,
                "current_seller": "Amazon.com.tr",
                "condition_label": "Yeni",
                "lowest_seen_price": 3000.0,
                "target_price": 5000.0,
            },
            decision,
        )
        assert "ACİL FİYAT HATASI ALARMI" in msg
        assert "3.000,00 TL" in msg
        assert "5.000,00 TL" in msg
        assert "&lt;Özel &amp; Yeni&gt;" in msg
        assert "Vatan Bilgisayar" in msg


# ======================================================================
# 7. Tam Tarama, Susturma, Erişim Kısıtı ve Dip Fiyat Güvenliği Testleri
# ======================================================================
class TestScannerWorkflow:
    def test_lowest_seen_price_only_updates_when_in_stock_and_positive(self, tmp_path: Path):
        db = Database(db_path=tmp_path / "dip_test.db")
        p1 = db.upsert_product(
            {
                "asin": "B0DIPTEST1",
                "url": "https://www.amazon.com.tr/dp/B0DIPTEST1",
                "name": "Dip Fiyat Test Ürünü",
                "current_amazon_price": 5000.0,
                "in_stock": True,
            }
        )
        assert p1["lowest_seen_price"] == 5000.0

        # Daha düşük ve stokta -> güncellenir
        p2 = db.upsert_product(
            {
                "asin": "B0DIPTEST1",
                "current_amazon_price": 4500.0,
                "in_stock": True,
            }
        )
        assert p2["lowest_seen_price"] == 4500.0

        # Stokta yok iken daha düşük fiyat gelse bile dip fiyat BOZULMAZ!
        p3 = db.upsert_product(
            {
                "asin": "B0DIPTEST1",
                "current_amazon_price": 100.0,
                "in_stock": False,
            }
        )
        assert p3["lowest_seen_price"] == 4500.0

        # Daha yüksek fiyat -> dip fiyat korunur
        p4 = db.upsert_product(
            {
                "asin": "B0DIPTEST1",
                "current_amazon_price": 4900.0,
                "in_stock": True,
            }
        )
        assert p4["lowest_seen_price"] == 4500.0

    def test_full_scan_notifies_real_deal_and_respects_mute_and_blocked(self, tmp_path: Path):
        db = Database(db_path=tmp_path / "scan_test.db")
        # Sadece 1 kural ve 1 ürün aktif bırakalım
        for r in db.list_rules():
            db.update_rule(r["id"], {"is_active": r["id"] == "rule_ps5"})
        for p in db.list_products():
            db.update_product_fields(p["id"], {"is_active": p["asin"] == "B0FHHV6CQK"})

        scanner = ScannerService(db=db)
        sent_messages: list[str] = []

        def fake_fetch(sess, asin, prefer_depo=False):
            if asin == "B0FHHV6CQK":
                return {
                    "ok": True,
                    "blocked": False,
                    "asin": "B0FHHV6CQK",
                    "url": "https://www.amazon.com.tr/dp/B0FHHV6CQK",
                    "title": "Logitech MX Master 4 Dokunsal Kablosuz Mouse",
                    "price": 4200.0,
                    "orig_price": 5200.0,
                    "seller": "Amazon.com.tr",
                    "in_stock": True,
                    "condition_label": "Yeni",
                    "image_url": "",
                    "breadcrumbs": ["Bilgisayar", "Fareler"],
                    "breadcrumbs_text": "Bilgisayar > Fareler",
                    "is_depo_verified": False,
                    "error": "",
                }
            # PS5 aramasından gelen gerçek konsol (bütçe içi + piyasa altı)
            return {
                "ok": True,
                "blocked": False,
                "asin": asin,
                "url": f"https://www.amazon.com.tr/dp/{asin}",
                "title": "Sony PlayStation 5 Slim 1 TB Dijital Sürüm Oyun Konsolu",
                "price": 24500.0,
                "orig_price": 28999.0,
                "seller": "Amazon.com.tr",
                "in_stock": True,
                "condition_label": "Yeni",
                "image_url": "",
                "breadcrumbs": ["Video Oyun ve Konsol", "PlayStation 5", "Konsollar"],
                "breadcrumbs_text": "Video Oyun ve Konsol > PlayStation 5 > Konsollar",
                "is_depo_verified": False,
                "error": "",
            }

        def fake_search(sess, keyword, category="", max_results=20):
            return {
                "ok": True,
                "blocked": False,
                "items": [
                    {
                        "asin": "B0PS5GAME1",
                        "url": "https://www.amazon.com.tr/dp/B0PS5GAME1",
                        "title": "EA Sports FC 25 PS5 Oyun",
                        "search_price": 2499.0,
                        "search_orig_price": None,
                        "has_used_offer": False,
                        "depo_hint_price": None,
                        "image_url": "",
                    },
                    {
                        "asin": "B0PS5REAL1",
                        "url": "https://www.amazon.com.tr/dp/B0PS5REAL1",
                        "title": "Sony PlayStation 5 Slim 1 TB Dijital Sürüm Oyun Konsolu",
                        "search_price": 24500.0,
                        "search_orig_price": 28999.0,
                        "has_used_offer": False,
                        "depo_hint_price": None,
                        "image_url": "",
                    },
                ],
                "error": "",
            }

        def fake_akakce(title, amazon_price=None, category_hint="", session=None):
            if "MX Master 4" in title:
                return {
                    "found": True,
                    "blocked": False,
                    "query": "Logitech MX Master 4",
                    "match_score": 95.0,
                    "akakce_url": "https://www.akakce.com/mx-master-4.html",
                    "akakce_title": "Logitech MX Master 4",
                    "akakce_min_price": 4200.0,
                    "akakce_min_store": "Amazon Türkiye",
                    "competitor_min_price": 5100.0,
                    "competitor_min_store": "Vatan Bilgisayar",
                    "market_median_price": 5200.0,
                    "offers": [],
                    "error": "",
                }
            return {
                "found": True,
                "blocked": False,
                "query": "Sony PlayStation 5 Slim 1 TB Dijital",
                "match_score": 90.0,
                "akakce_url": "https://www.akakce.com/ps5-slim.html",
                "akakce_title": "Sony PlayStation 5 Slim 1 TB Dijital",
                "akakce_min_price": 24500.0,
                "akakce_min_store": "Amazon Türkiye",
                "competitor_min_price": 27999.0,
                "competitor_min_store": "Hepsiburada",
                "market_median_price": 28500.0,
                "offers": [],
                "error": "",
            }

        def fake_send(text, chat_id=None, token=None, disable_web_page_preview=False):
            sent_messages.append(text)
            return True, ""

        with (
            patch("scrapers.amazon_scraper.create_session", return_value=None),
            patch("scrapers.akakce_scraper.create_akakce_session", return_value=None),
            patch("scrapers.amazon_scraper.fetch_product_page", side_effect=fake_fetch),
            patch("scrapers.amazon_scraper.search_amazon_products", side_effect=fake_search),
            patch("scrapers.akakce_scraper.lookup_akakce_market", side_effect=fake_akakce),
            patch("engine.telegram_bot.send_message", side_effect=fake_send),
            patch("engine.scanner.time.sleep", return_value=None),
            patch.object(scanner._stop_event, "wait", return_value=False),
        ):
            res = scanner.run_full_scan(trigger="test")

        assert res["ok"] is True
        assert res["alerts_sent"] == 2  # MX Master 4 + PS5 Slim
        assert len(sent_messages) == 2
        # FC 25 oyunu elenmiş olmalı!
        rejected = db.list_rejected_deals()
        assert any(r["asin"] == "B0PS5GAME1" for r in rejected)
        # 2. kez tarandığında 24 saat soğuma devrede olmalı -> 0 yeni bildirim!
        sent_messages.clear()
        with (
            patch("scrapers.amazon_scraper.create_session", return_value=None),
            patch("scrapers.akakce_scraper.create_akakce_session", return_value=None),
            patch("scrapers.amazon_scraper.fetch_product_page", side_effect=fake_fetch),
            patch("scrapers.amazon_scraper.search_amazon_products", side_effect=fake_search),
            patch("scrapers.akakce_scraper.lookup_akakce_market", side_effect=fake_akakce),
            patch("engine.telegram_bot.send_message", side_effect=fake_send),
            patch("engine.scanner.time.sleep", return_value=None),
            patch.object(scanner._stop_event, "wait", return_value=False),
        ):
            res2 = scanner.run_full_scan(trigger="test_cooldown")
        assert res2["alerts_sent"] == 0
        assert len(sent_messages) == 0

    def test_blocked_scrape_handled_gracefully(self, tmp_path: Path):
        db = Database(db_path=tmp_path / "blocked_test.db")
        for r in db.list_rules():
            db.update_rule(r["id"], {"is_active": False})
        for p in db.list_products():
            db.update_product_fields(p["id"], {"is_active": p["asin"] == "B0FHHV6CQK"})

        scanner = ScannerService(db=db)
        blocked_resp = {
            "ok": False,
            "blocked": True,
            "asin": "B0FHHV6CQK",
            "url": "https://www.amazon.com.tr/dp/B0FHHV6CQK",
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
        with (
            patch("scrapers.amazon_scraper.create_session", return_value=None),
            patch("scrapers.akakce_scraper.create_akakce_session", return_value=None),
            patch("scrapers.amazon_scraper.fetch_product_page", return_value=blocked_resp),
            patch("engine.scanner.time.sleep", return_value=None),
        ):
            res = scanner.run_full_scan(trigger="test_blocked")

        assert res["ok"] is True
        assert res["blocked_count"] == 1
        assert db.get_state("last_scan_status") == "Kısmi (Erişim Kısıtı)"
        assert db.get_state("is_scanning") == "0"


class TestRealWorldRegressions:
    def test_clean_seller_triple_repetition(self):
        assert (
            clean_seller_name("Satıcı VATAN BİLGİSAYAR VATAN BİLGİSAYAR Satıcı VATAN BİLGİSAYAR")
            == "VATAN BİLGİSAYAR"
        )

    def test_aod_empty_offscreen_falls_back_to_whole_fraction(self):
        html = """
        <div id="aod-offer">
          <div id="aod-offer-heading">Yeni</div>
          <span class="a-price">
            <span class="a-offscreen"> </span>
            <span aria-hidden="true">
              <span class="a-price-whole">5.188<span class="a-price-decimal">,</span></span>
              <span class="a-price-fraction">30</span>
            </span>
          </span>
          <div id="aod-offer-soldBy"><a>JetKlik</a></div>
        </div>
        """
        parsed = parse_aod_offers_html(html)
        assert parsed["best_new"] is not None
        assert parsed["best_new"]["price"] == 5188.3
        assert parsed["best_new"]["seller"] == "JetKlik"

    def test_akakce_canonical_multi_offer_beats_inflated_dropshipper(self):
        amazon_title = (
            "Logitech MX Master 3S Bluetooth Edition Performans Kablosuz Mouse, "
            "8.000 DPI, Sessiz, Ergonomik, Ultra Hızlı Kaydırma, Siyah"
        )
        canonical_score = score_akakce_candidate(
            amazon_title,
            "Logitech Mx Master 3s Bluetooth Edition 910-007501 Şarjlı Sessiz Optik Kablosuz Mouse",
            amazon_price=5188.3,
            candidate_price=4643.0,
            offer_count=30,
        )
        dropshipper_score = score_akakce_candidate(
            amazon_title,
            "Kursan Logitech Mx Master 3s Performans Kablosuz Mouse, 8.000 Dpı, Sessiz, Ergonomik, Ultra Hızlı Kaydırma, Çoklu Cihaz Özelliği, Bluetooth, Logi Bolt USB Alıcı, Siyah - Adaçayı",
            amazon_price=5188.3,
            candidate_price=13590.28,
            offer_count=1,
        )
        combo_score = score_akakce_candidate(
            amazon_title,
            "Logitech MX Master 3S Combo Klavye Mouse Seti",
            amazon_price=5188.3,
            candidate_price=9500.0,
            offer_count=10,
        )
        business_score = score_akakce_candidate(
            "Logitech MX Master 4 Dokunsal Kablosuz Mouse",
            "Logitech MX Master 4 For Business Kurumsal Mouse",
            amazon_price=5880.0,
            candidate_price=6914.0,
            offer_count=5,
        )
        assert canonical_score > dropshipper_score
        assert canonical_score >= 70.0
        assert combo_score == -100.0
        assert business_score == -100.0

    def test_failed_telegram_delivery_does_not_trigger_cooldown(self, tmp_path: Path):
        db = Database(db_path=tmp_path / "failed_tg_cooldown.db")
        # Başarısız Telegram gönderimi (sent_to_telegram=False) 24 saat soğumayı tetiklememeli
        db.add_notification(
            asin="B0NETFAIL1",
            product_name="Test Ürün",
            alert_type="market_deal",
            amazon_price=4000.0,
            market_ref_price=5000.0,
            market_store="Trendyol",
            savings_tl=1000.0,
            savings_pct=20.0,
            deal_score=85,
            sent_to_telegram=False,
        )
        assert db.get_recent_notification("B0NETFAIL1", hours=24.0) is None
        assert db.count_notifications(hours=24.0) == 0
        assert db.count_notifications() == 0

        # Başarılı gönderim sonrasında soğuma ve sayaç aktif olmalı
        db.add_notification(
            asin="B0NETFAIL1",
            product_name="Test Ürün",
            alert_type="market_deal",
            amazon_price=4000.0,
            market_ref_price=5000.0,
            market_store="Trendyol",
            savings_tl=1000.0,
            savings_pct=20.0,
            deal_score=85,
            sent_to_telegram=True,
        )
        recent = db.get_recent_notification("B0NETFAIL1", hours=24.0)
        assert recent is not None
        assert recent["sent_to_telegram"] is True
        assert db.count_notifications(hours=24.0) == 1
        assert db.count_notifications() == 1

    def test_high_tier_iphone_5000_tl_drop_not_blocked_by_3pct_small_fluctuation(self):
        # 175.000 TL piyasa fiyatlı üst segment iPhone'da 5.000 TL gerçek indirim (%2.86) onaylanmalı
        dec_ok = evaluate_deal(
            amazon_price=170000.0,
            in_stock=True,
            seller="Amazon.com.tr",
            competitor_min_price=175000.0,
            competitor_min_store="Hepsiburada",
            is_phone_rule=True,
        )
        assert dec_ok.should_notify is True
        assert dec_ok.alert_type == "market_deal"

        # Aynı segmentte 4.900 TL indirim ise telefon eşiğinden (PHONE_THRESHOLD_NOT_MET) elenmeli
        dec_short = evaluate_deal(
            amazon_price=170100.0,
            in_stock=True,
            seller="Amazon.com.tr",
            competitor_min_price=175000.0,
            competitor_min_store="Hepsiburada",
            is_phone_rule=True,
        )
        assert dec_short.should_notify is False
        assert dec_short.rejection_code == "PHONE_THRESHOLD_NOT_MET"


class TestGitHubActionsAndSecurity:
    def test_no_hardcoded_telegram_secrets_in_config(self):
        import re

        token_pattern = re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{25,}\b")
        chat_id_pattern = re.compile(r"-100\d{7,}")

        tracked_files = [
            config.BASE_DIR / "config.py",
            config.BASE_DIR / "run_once.py",
            config.BASE_DIR / "engine" / "telegram_bot.py",
            config.BASE_DIR / ".github" / "workflows" / "akilli_takip.yml",
            config.BASE_DIR / ".env.example",
            config.BASE_DIR / "README.md",
            config.BASE_DIR / "tests" / "test_system.py",
        ]
        for file_path in tracked_files:
            content = file_path.read_text(encoding="utf-8")
            assert not token_pattern.search(content), f"{file_path.name} içinde açık token bulundu!"
            assert not chat_id_pattern.search(content), f"{file_path.name} içinde açık chat_id bulundu!"

        cfg_src = (config.BASE_DIR / "config.py").read_text(encoding="utf-8")
        assert 'os.getenv("TELEGRAM_TOKEN"' in cfg_src
        assert 'os.getenv("CHAT_ID"' in cfg_src

        gitignore = (config.BASE_DIR / ".gitignore").read_text(encoding="utf-8")
        assert ".env" in gitignore
        assert "data/*.db" in gitignore

    def test_github_workflow_exists_and_valid(self):
        import yaml

        wf_path = config.BASE_DIR / ".github" / "workflows" / "akilli_takip.yml"
        assert wf_path.exists()
        wf_text = wf_path.read_text(encoding="utf-8")
        assert "17 * * * *" in wf_text
        assert "timeout-minutes: 330" in wf_text
        assert "duration_minutes" in wf_text
        assert "workflow_dispatch" in wf_text
        assert "secrets.TELEGRAM_TOKEN" in wf_text
        assert "secrets.CHAT_ID" in wf_text
        assert "WORKFLOW_PAT" in wf_text
        assert "workflows/akilli_takip.yml/dispatches" in wf_text
        assert "!cancelled()" in wf_text
        assert "run_once.py" in wf_text

        # GitHub Actions kuralı: `if:` ifadelerinde `secrets.` kullanılamaz
        for line in wf_text.splitlines():
            if line.lstrip().startswith("if:"):
                assert "secrets." not in line, f"if koşulunda secrets kullanılamaz: {line}"

        parsed = yaml.safe_load(wf_text)
        assert isinstance(parsed, dict)
        assert "jobs" in parsed and "scan" in parsed["jobs"]

    def test_telegram_poll_once_processes_commands_and_handles_409(self, tmp_path: Path):
        from engine.telegram_bot import TelegramRemoteController

        db = Database(db_path=tmp_path / "tg_poll.db")
        scanner = ScannerService(db=db)
        ctrl = TelegramRemoteController(db=db, scanner=scanner, token="dummy-token", chat_id="-100999")

        sent_replies: list[dict] = []

        def fake_get(url, params=None, timeout=None):
            return SimpleNamespace(
                status_code=200,
                content=b"{}",
                json=lambda: {
                    "ok": True,
                    "result": [
                        {
                            "update_id": 501,
                            "message": {
                                "text": "/tara",
                                "chat": {"id": -100999, "type": "supergroup"},
                            },
                        }
                    ],
                },
            )

        def fake_send(**kwargs):
            sent_replies.append(kwargs)
            return True, ""

        with (
            patch("engine.telegram_bot.requests.get", side_effect=fake_get),
            patch("engine.telegram_bot.send_message", side_effect=fake_send),
            patch.object(scanner, "trigger_scan_async") as mock_async,
        ):
            count = ctrl.poll_once(timeout=0, allow_async_scan=False)

        assert count == 1
        assert mock_async.call_count == 0
        assert len(sent_replies) == 1
        assert "şimdi başlatılıyor" in sent_replies[0]["text"]
        assert db.get_state("telegram_last_update_id") == "501"

        # HTTP 409 çakışma durumunda hata fırlatmadan 0 dönmeli
        with patch(
            "engine.telegram_bot.requests.get",
            return_value=SimpleNamespace(status_code=409, content=b"", json=lambda: {}),
        ):
            assert ctrl.poll_once(timeout=0, allow_async_scan=False) == 0

    def test_run_once_main_executes_and_writes_summary(self, tmp_path: Path):
        import run_once

        db_path = tmp_path / "run_once.db"
        summary_path = tmp_path / "summary.md"

        fake_result = {
            "ok": True,
            "started": True,
            "checked_products": 4,
            "checked_rules": 4,
            "alerts_sent": 1,
            "rejected_count": 12,
            "blocked_count": 0,
            "summary": "4 ürün, 4 kural tarandı | 1 bildirim, 12 elendi",
        }

        with (
            patch("engine.telegram_bot.TelegramRemoteController.poll_once", return_value=2),
            patch("engine.scanner.ScannerService.run_full_scan", return_value=fake_result),
        ):
            exit_code = run_once.main(
                [
                    "--db-path",
                    str(db_path),
                    "--summary-file",
                    str(summary_path),
                ]
            )

        assert exit_code == 0
        assert summary_path.exists()
        summary_text = summary_path.read_text(encoding="utf-8")
        assert "Akıllı Amazon Fırsat Tarayıcı Özeti" in summary_text
        assert "Gönderilen Telegram Bildirimi" in summary_text
        assert "4 ürün, 4 kural tarandı" in summary_text

    def test_run_once_loop_mode_runs_multiple_rounds_and_stops_cleanly(self, tmp_path: Path):
        import run_once

        db_path = tmp_path / "run_once_loop.db"
        summary_path = tmp_path / "loop_summary.md"

        fake_result = {
            "ok": True,
            "started": True,
            "checked_products": 3,
            "checked_rules": 4,
            "alerts_sent": 1,
            "rejected_count": 10,
            "blocked_count": 0,
            "summary": "3 ürün, 4 kural tarandı | 1 bildirim, 10 elendi",
        }

        clock = {"now": 1000.0}

        def fake_monotonic():
            return clock["now"]

        def fake_sleep(sec: float):
            clock["now"] += float(sec)

        def fake_scan(trigger: str = "github_actions"):
            clock["now"] += 2.0
            return dict(fake_result)

        with (
            patch("run_once.time.monotonic", side_effect=fake_monotonic),
            patch("run_once.time.sleep", side_effect=fake_sleep),
            patch("engine.telegram_bot.TelegramRemoteController.poll_once", return_value=1),
            patch("engine.scanner.ScannerService.run_full_scan", side_effect=fake_scan),
        ):
            # 0.5 dk = 30 sn süre, 10 sn aralık, her tur 2 sn -> 3 tur dönüp durmalı
            exit_code = run_once.main(
                [
                    "--db-path",
                    str(db_path),
                    "--summary-file",
                    str(summary_path),
                    "--duration-minutes",
                    "0.5",
                    "--interval-seconds",
                    "10",
                ]
            )

        assert exit_code == 0
        summary_text = summary_path.read_text(encoding="utf-8")
        assert "| **Tamamlanan Tur** | 3 |" in summary_text
        assert "| **Taranan Ürün (Toplam)** | 9 |" in summary_text
        assert "| **Gönderilen Telegram Bildirimi** | 3 |" in summary_text




