"""Çift aşamalı Amazon + Akakçe tarama ve arka plan zamanlayıcı servisi."""

from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any

import config
from database import Database, now_iso
from engine import telegram_bot
from engine.arbiter import DealDecision, evaluate_deal
from scrapers import akakce_scraper, amazon_scraper, word_match

logger = logging.getLogger("akilli_takip.scanner")

# Bir kural taramasında Stage-2 ürün sayfasına girilecek en fazla aday sayısı
MAX_STAGE2_CANDIDATES_PER_RULE = 8

# Bildirilmeye değer ret kodları (elenenler sekmesinde görünür)
LOGGABLE_REJECTION_CODES = {
    "FAKE_DISCOUNT_ABOVE_MARKET",
    "SMALL_FLUCTUATION",
    "PHONE_THRESHOLD_NOT_MET",
    "THRESHOLD_NOT_MET",
    "COOLDOWN_24H",
    "WRONG_CATEGORY_ACCESSORY",
    "PRICE_OUT_OF_RANGE",
    "OUT_OF_STOCK",
    "NOT_DEPO_OFFER",
    "SCRAPE_BLOCKED",
}


class ScannerService:
    """Thread-safe ürün/kural tarama motoru ve arka plan zamanlayıcı."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._scan_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._scheduler_thread: threading.Thread | None = None
        self._last_scan_monotonic: float = 0.0

    @property
    def is_scanning(self) -> bool:
        return self._scan_lock.locked()

    # ------------------------------------------------------------------
    # Arka Plan Zamanlayıcı Yaşam Döngüsü
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._stop_event.clear()
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="SmartScannerScheduler",
            daemon=True,
        )
        self._scheduler_thread.start()
        logger.info("Arka plan tarama zamanlayıcısı başlatıldı.")

    def stop(self) -> None:
        self._stop_event.set()

    def _scheduler_loop(self) -> None:
        # Uygulama ilk açıldığında arayüz hızlıca açılsın diye 8 saniye bekle
        if self._stop_event.wait(8.0):
            return

        while not self._stop_event.is_set():
            try:
                interval = int(
                    self.db.get_state("scan_interval_seconds", str(config.DEFAULT_SCAN_INTERVAL))
                )
                interval = max(config.MIN_SCAN_INTERVAL, min(config.MAX_SCAN_INTERVAL, interval))
            except ValueError:
                interval = config.DEFAULT_SCAN_INTERVAL

            now_m = time.monotonic()
            if self._last_scan_monotonic == 0.0 or (now_m - self._last_scan_monotonic) >= interval:
                try:
                    self.run_full_scan(trigger="scheduler")
                except Exception as exc:
                    logger.exception("Zamanlayıcı tarama hatası: %s", exc)
                self._last_scan_monotonic = time.monotonic()

            # 5 saniyelik küçük adımlarla bekle ki ayar değişikliği veya durdurma anında algılansın
            self._stop_event.wait(5.0)

    def trigger_scan_async(self, trigger: str = "api") -> bool:
        """Çakışma yoksa arka planda tek seferlik tam tarama başlatır."""
        if self.is_scanning:
            return False
        t = threading.Thread(
            target=self.run_full_scan,
            kwargs={"trigger": trigger},
            name=f"ManualScan-{trigger}",
            daemon=True,
        )
        t.start()
        return True

    # ------------------------------------------------------------------
    # Tek Ürün Ekleme / Yenileme / Puan Yeniden Hesaplama
    # ------------------------------------------------------------------
    def _evaluate_and_pack_product(
        self,
        existing: dict | None,
        amz_data: dict,
        ak_data: dict,
        target_price: float,
        category_tag: str,
        source_type: str,
        rule: dict | None = None,
        custom_name: str = "",
    ) -> tuple[dict, DealDecision]:
        asin = amz_data["asin"].upper()
        title = (
            custom_name.strip()
            or amz_data.get("title")
            or (existing["name"] if existing else f"Amazon Ürün ({asin})")
        )

        # Soğuma bilgisi
        recent_notif = self.db.get_recent_notification(asin, hours=config.COOLDOWN_HOURS)
        last_notified_price = recent_notif["amazon_price"] if recent_notif else None
        hours_since = recent_notif.get("hours_ago") if recent_notif else None

        is_phone = bool(rule["is_phone_rule"]) if rule else False
        is_depo = (source_type == "depo") or ("amazon depo" in (amz_data.get("seller") or "").lower())
        min_disc_tl = float(rule["min_discount_tl"]) if rule else config.DEFAULT_MIN_DISCOUNT_TL
        min_disc_pct = float(rule["min_discount_pct"]) if rule else config.DEFAULT_MIN_DISCOUNT_PCT

        ak_min_p = ak_data.get("akakce_min_price") if ak_data.get("found") else (
            existing.get("akakce_min_price") if existing else None
        )
        ak_min_s = ak_data.get("akakce_min_store") if ak_data.get("found") else (
            existing.get("akakce_min_store", "") if existing else ""
        )
        comp_min_p = ak_data.get("competitor_min_price") if ak_data.get("found") else (
            existing.get("akakce_competitor_min_price") if existing else None
        )
        comp_min_s = ak_data.get("competitor_min_store") if ak_data.get("found") else (
            existing.get("akakce_competitor_min_store", "") if existing else ""
        )
        market_median = ak_data.get("market_median_price") if ak_data.get("found") else (
            existing.get("akakce_market_median") if existing else None
        )
        offers = ak_data.get("offers") if ak_data.get("found") else (
            existing.get("akakce_offers", []) if existing else []
        )

        decision = evaluate_deal(
            amazon_price=amz_data.get("price"),
            in_stock=bool(amz_data.get("in_stock", False)),
            competitor_min_price=comp_min_p,
            akakce_min_price=ak_min_p,
            competitor_min_store=comp_min_s,
            akakce_min_store=ak_min_s,
            target_price=target_price,
            lowest_seen_price=existing.get("lowest_seen_price") if existing else None,
            previous_price=existing.get("current_amazon_price") if existing else None,
            seller=amz_data.get("seller") or "",
            is_phone_rule=is_phone,
            is_depo=is_depo,
            min_discount_tl=min_disc_tl,
            min_discount_pct=min_disc_pct,
            last_notified_price=last_notified_price,
            hours_since_last_notification=hours_since,
            source_type=source_type,
        )

        payload = {
            "asin": asin,
            "url": amz_data.get("url") or amazon_scraper.canonical_amazon_url(asin),
            "name": title,
            "image_url": amz_data.get("image_url") or "",
            "category_tag": category_tag or (existing.get("category_tag", "") if existing else ""),
            "source_type": source_type,
            "rule_id": rule["id"] if rule else (existing.get("rule_id") if existing else None),
            "target_price": target_price,
            "current_amazon_price": amz_data.get("price"),
            "amazon_orig_price": amz_data.get("orig_price"),
            "current_seller": amz_data.get("seller") or "",
            "in_stock": bool(amz_data.get("in_stock", False)),
            "condition_label": amz_data.get("condition_label") or "Yeni",
            "akakce_url": ak_data.get("akakce_url") if ak_data.get("found") else (
                existing.get("akakce_url", "") if existing else ""
            ),
            "akakce_title": ak_data.get("akakce_title") if ak_data.get("found") else (
                existing.get("akakce_title", "") if existing else ""
            ),
            "akakce_min_price": ak_min_p,
            "akakce_min_store": ak_min_s,
            "akakce_competitor_min_price": comp_min_p,
            "akakce_competitor_min_store": comp_min_s,
            "akakce_market_median": market_median,
            "akakce_offers": offers,
            "deal_score": decision.deal_score,
            "deal_verdict": decision.deal_verdict,
            "deal_reason": decision.deal_reason,
            "is_active": True,
            "last_checked_at": now_iso(),
        }
        return payload, decision

    def _dispatch_notification(self, product: dict, decision: DealDecision) -> bool:
        """Bot susturulmadıysa Telegram'a bildirim gönderir ve notifications tablosuna kaydeder."""
        if self.db.get_state("is_muted", "0") == "1":
            logger.info("Bot susturulduğu için bildirim atlandı: %s", product["asin"])
            return False

        msg_text = telegram_bot.format_deal_message(product, decision)
        sent_ok, err = telegram_bot.send_message(msg_text)
        self.db.add_notification(
            product_id=product.get("id"),
            asin=product["asin"],
            product_name=product["name"],
            alert_type=decision.alert_type or "market_deal",
            amazon_price=float(product["current_amazon_price"]),
            market_ref_price=decision.market_ref_price,
            market_store=decision.market_ref_store,
            savings_tl=decision.market_diff_tl,
            savings_pct=decision.market_diff_pct,
            deal_score=decision.deal_score,
            message_text=msg_text,
            sent_to_telegram=sent_ok,
            telegram_error=err,
        )
        return sent_ok

    def add_or_refresh_product_by_url(
        self,
        url: str,
        target_price: float = 0.0,
        category_tag: str = "",
        custom_name: str = "",
    ) -> tuple[dict, str | None]:
        """Link veya ASIN'den ürünü Amazon + Akakçe ile canlı sorgulayıp kaydeder."""
        amz_session = amazon_scraper.create_session(warmup=False)
        asin = amazon_scraper.extract_asin(url, session=amz_session)
        if not asin:
            raise ValueError("Geçerli bir Amazon.com.tr ürün linki veya 10 haneli ASIN kodu bulunamadı.")

        existing = self.db.get_product_by_asin(asin)
        eff_target = float(target_price or 0.0)
        if eff_target <= 0 and existing:
            eff_target = float(existing.get("target_price") or 0.0)

        amz_data = amazon_scraper.fetch_product_page(amz_session, asin)
        warning: str | None = None

        if not amz_data.get("ok"):
            warning = amz_data.get("error") or "Amazon sayfasından canlı veri çekilemedi; ürün kaydedildi."
            saved = self.db.upsert_product(
                {
                    "asin": asin,
                    "url": amazon_scraper.canonical_amazon_url(asin),
                    "name": custom_name.strip()
                    or (existing["name"] if existing else f"Amazon Ürün ({asin})"),
                    "category_tag": category_tag or (existing.get("category_tag", "") if existing else ""),
                    "source_type": "manual",
                    "target_price": eff_target,
                    "force_target_price": eff_target > 0,
                    "deal_verdict": "Erişim Kısıtı (Tekrar Denenecek)" if amz_data.get("blocked") else "Bekliyor",
                    "deal_reason": warning,
                    "last_checked_at": now_iso(),
                }
            )
            return saved, warning

        ak_session = akakce_scraper.create_akakce_session()
        ak_data = akakce_scraper.lookup_akakce_market(
            title=amz_data.get("title") or custom_name or asin,
            amazon_price=amz_data.get("price"),
            category_hint=category_tag,
            session=ak_session,
        )
        if ak_data.get("blocked"):
            warning = "Akakçe geçici erişim kısıtı verdi; Amazon fiyatı kaydedildi."

        payload, decision = self._evaluate_and_pack_product(
            existing=existing,
            amz_data=amz_data,
            ak_data=ak_data,
            target_price=eff_target,
            category_tag=category_tag,
            source_type="manual",
            custom_name=custom_name,
        )
        if eff_target > 0:
            payload["force_target_price"] = True

        saved = self.db.upsert_product(payload)
        self.db.add_price_history(
            product_id=saved["id"],
            asin=saved["asin"],
            amazon_price=saved["current_amazon_price"],
            amazon_orig_price=saved["amazon_orig_price"],
            akakce_min_price=saved["akakce_min_price"],
            akakce_competitor_min_price=saved["akakce_competitor_min_price"],
            akakce_min_store=saved["akakce_competitor_min_store"] or saved["akakce_min_store"],
            seller=saved["current_seller"],
            in_stock=saved["in_stock"],
            deal_score=saved["deal_score"],
        )
        return saved, warning

    def refresh_single_product(self, product_id: int) -> tuple[dict | None, str | None]:
        """Tek bir kayıtlı ürünü anlık olarak Amazon + Akakçe üzerinden yeniler."""
        prod = self.db.get_product(product_id)
        if not prod:
            return None, None

        amz_session = amazon_scraper.create_session(warmup=False)
        ak_session = akakce_scraper.create_akakce_session()
        rule = self.db.get_rule(prod["rule_id"]) if prod.get("rule_id") else None
        prefer_depo = prod.get("source_type") == "depo"

        amz_data = amazon_scraper.fetch_product_page(amz_session, prod["asin"], prefer_depo=prefer_depo)
        if not amz_data.get("ok"):
            return prod, amz_data.get("error") or "Amazon sayfası yenilenemedi."

        ak_data = akakce_scraper.lookup_akakce_market(
            title=amz_data.get("title") or prod["name"],
            amazon_price=amz_data.get("price"),
            category_hint=prod.get("category_tag") or "",
            session=ak_session,
        )
        warning = "Akakçe geçici erişim kısıtı verdi." if ak_data.get("blocked") else None

        payload, decision = self._evaluate_and_pack_product(
            existing=prod,
            amz_data=amz_data,
            ak_data=ak_data,
            target_price=float(prod.get("target_price") or 0.0),
            category_tag=prod.get("category_tag") or "",
            source_type=prod.get("source_type") or "manual",
            rule=rule,
        )
        saved = self.db.upsert_product(payload)
        self.db.add_price_history(
            product_id=saved["id"],
            asin=saved["asin"],
            amazon_price=saved["current_amazon_price"],
            amazon_orig_price=saved["amazon_orig_price"],
            akakce_min_price=saved["akakce_min_price"],
            akakce_competitor_min_price=saved["akakce_competitor_min_price"],
            akakce_min_store=saved["akakce_competitor_min_store"] or saved["akakce_min_store"],
            seller=saved["current_seller"],
            in_stock=saved["in_stock"],
            deal_score=saved["deal_score"],
        )

        if decision.should_notify:
            self._dispatch_notification(saved, decision)
        elif decision.rejection_code in LOGGABLE_REJECTION_CODES:
            self.db.add_rejected_deal(
                asin=saved["asin"],
                product_name=saved["name"],
                reason_code=decision.rejection_code,
                reason_detail=decision.rejection_detail,
                url=saved["url"],
                rule_id=saved.get("rule_id"),
                rule_name=rule["name"] if rule else "Manuel Takip",
                amazon_price=saved["current_amazon_price"],
                market_ref_price=decision.market_ref_price,
                market_store=decision.market_ref_store,
            )

        return saved, warning

    def recalculate_product_score(self, product_id: int) -> dict | None:
        """Hedef fiyat / ürün bilgisi değiştiğinde dış istek atmadan puanı ve kararı anında günceller."""
        prod = self.db.get_product(product_id)
        if not prod:
            return None
        if prod.get("current_amazon_price") is None:
            return prod

        rule = self.db.get_rule(prod["rule_id"]) if prod.get("rule_id") else None
        recent_notif = self.db.get_recent_notification(prod["asin"], hours=config.COOLDOWN_HOURS)

        decision = evaluate_deal(
            amazon_price=prod["current_amazon_price"],
            in_stock=bool(prod["in_stock"]),
            competitor_min_price=prod.get("akakce_competitor_min_price"),
            akakce_min_price=prod.get("akakce_min_price"),
            competitor_min_store=prod.get("akakce_competitor_min_store") or "",
            akakce_min_store=prod.get("akakce_min_store") or "",
            target_price=float(prod.get("target_price") or 0.0),
            lowest_seen_price=prod.get("lowest_seen_price"),
            previous_price=prod.get("current_amazon_price"),
            seller=prod.get("current_seller") or "",
            is_phone_rule=bool(rule["is_phone_rule"]) if rule else False,
            is_depo=(prod.get("source_type") == "depo"),
            min_discount_tl=float(rule["min_discount_tl"]) if rule else config.DEFAULT_MIN_DISCOUNT_TL,
            min_discount_pct=float(rule["min_discount_pct"]) if rule else config.DEFAULT_MIN_DISCOUNT_PCT,
            last_notified_price=recent_notif["amazon_price"] if recent_notif else None,
            hours_since_last_notification=recent_notif.get("hours_ago") if recent_notif else None,
            source_type=prod.get("source_type") or "manual",
        )
        return self.db.update_product_fields(
            product_id,
            {
                "deal_score": decision.deal_score,
                "deal_verdict": decision.deal_verdict,
                "deal_reason": decision.deal_reason,
            },
        )

    # ------------------------------------------------------------------
    # Tam Tarama Döngüsü (Manuel Ürünler + Keşif / Depo Kuralları)
    # ------------------------------------------------------------------
    @staticmethod
    def _stage1_quick_filter(card: dict, rule: dict) -> tuple[bool, str]:
        """Stage-1 arama kartında belirgin uyumsuzları Stage-2 isteği atmadan hızlıca eler."""
        title = card.get("title") or ""
        price = card.get("depo_hint_price") if rule.get("rule_type") == "depo" else card.get("search_price")
        min_p = float(rule.get("min_price") or 0.0)
        max_p = float(rule.get("max_price") or 0.0)

        # Çok geniş toleranslı ön fiyat kontrolü (depo/varyasyon farkları için %15 tolerans)
        if price is not None and price > 0:
            if max_p > 0 and price > max_p * 1.15:
                return False, f"Arama fiyatı ({price:,.0f} TL) bütçe üst sınırının üzerinde."
            if min_p > 0 and price < min_p * 0.5:
                return False, f"Arama fiyatı ({price:,.0f} TL) kural alt sınırının çok altında (olası aksesuar)."

        # Belirgin aksesuar / yasaklı kelimeler (PS5 bundle istisnası hariç)
        is_ps5 = amazon_scraper._is_ps5_rule(rule)
        for ex in rule.get("exclude_words") or []:
            if is_ps5 and (word_match(title, "konsol") or word_match(title, "bundle")):
                continue
            if word_match(title, ex):
                return False, f"Ön filtre: hariç tutulan kelime ('{ex}')"

        return True, ""

    def run_full_scan(self, trigger: str = "scheduler") -> dict:
        """Çakışmasız tam tarama: 1) Aktif ürünler, 2) Aktif arama & Amazon Depo kuralları."""
        if not self._scan_lock.acquire(blocking=False):
            return {"ok": True, "started": False, "message": "Tarama zaten devam ediyor."}

        checked_products = 0
        checked_rules = 0
        alerts_sent = 0
        rejected_count = 0
        blocked_count = 0
        checked_asins: set[str] = set()

        try:
            self.db.set_state("is_scanning", "1")
            self.db.set_state("last_scan_started_at", now_iso())
            self.db.set_state("last_scan_status", "Taranıyor...")
            logger.info("Tam tarama başlatıldı (tetikleyici=%s).", trigger)

            amz_session = amazon_scraper.create_session(warmup=True)
            ak_session = akakce_scraper.create_akakce_session()

            # 1. AŞAMA: Aktif Takip Edilen Ürünler
            active_products = self.db.list_products(only_active=True)
            for prod in active_products:
                if self._stop_event.is_set():
                    break
                asin = prod["asin"].upper()
                checked_asins.add(asin)
                prefer_depo = prod.get("source_type") == "depo"
                rule = self.db.get_rule(prod["rule_id"]) if prod.get("rule_id") else None

                amz_data = amazon_scraper.fetch_product_page(amz_session, asin, prefer_depo=prefer_depo)
                if amz_data.get("blocked"):
                    blocked_count += 1
                    self.db.add_rejected_deal(
                        asin=asin,
                        product_name=prod["name"],
                        reason_code="SCRAPE_BLOCKED",
                        reason_detail=amz_data.get("error") or "Amazon erişim kısıtı verdi.",
                        url=prod["url"],
                        rule_name="Manuel Takip",
                    )
                    time.sleep(random.uniform(2.0, 3.5))
                    continue

                if not amz_data.get("ok"):
                    continue

                ak_data = akakce_scraper.lookup_akakce_market(
                    title=amz_data.get("title") or prod["name"],
                    amazon_price=amz_data.get("price"),
                    category_hint=prod.get("category_tag") or "",
                    session=ak_session,
                )
                if ak_data.get("blocked"):
                    blocked_count += 1

                payload, decision = self._evaluate_and_pack_product(
                    existing=prod,
                    amz_data=amz_data,
                    ak_data=ak_data,
                    target_price=float(prod.get("target_price") or 0.0),
                    category_tag=prod.get("category_tag") or "",
                    source_type=prod.get("source_type") or "manual",
                    rule=rule,
                )
                saved = self.db.upsert_product(payload)
                self.db.add_price_history(
                    product_id=saved["id"],
                    asin=saved["asin"],
                    amazon_price=saved["current_amazon_price"],
                    amazon_orig_price=saved["amazon_orig_price"],
                    akakce_min_price=saved["akakce_min_price"],
                    akakce_competitor_min_price=saved["akakce_competitor_min_price"],
                    akakce_min_store=saved["akakce_competitor_min_store"] or saved["akakce_min_store"],
                    seller=saved["current_seller"],
                    in_stock=saved["in_stock"],
                    deal_score=saved["deal_score"],
                )
                checked_products += 1

                if decision.should_notify:
                    if self._dispatch_notification(saved, decision):
                        alerts_sent += 1
                elif decision.rejection_code in LOGGABLE_REJECTION_CODES:
                    rejected_count += 1
                    self.db.add_rejected_deal(
                        asin=saved["asin"],
                        product_name=saved["name"],
                        reason_code=decision.rejection_code,
                        reason_detail=decision.rejection_detail,
                        url=saved["url"],
                        rule_id=saved.get("rule_id"),
                        rule_name=rule["name"] if rule else "Manuel Takip",
                        amazon_price=saved["current_amazon_price"],
                        market_ref_price=decision.market_ref_price,
                        market_store=decision.market_ref_store,
                    )

                if self._stop_event.wait(random.uniform(1.0, 2.0)):
                    break

            # 2. AŞAMA: Aktif Keşif & Amazon Depo Kuralları
            active_rules = self.db.list_rules(only_active=True)
            for rule in active_rules:
                if self._stop_event.is_set():
                    break
                checked_rules += 1
                is_depo_rule = rule.get("rule_type") == "depo"

                if is_depo_rule:
                    search_res = amazon_scraper.search_amazon_depo_phones(
                        amz_session,
                        keyword=rule.get("keyword") or "cep telefonu",
                        max_results=20,
                    )
                else:
                    search_res = amazon_scraper.search_amazon_products(
                        amz_session,
                        keyword=rule["keyword"],
                        category=rule.get("amazon_category") or "",
                        max_results=20,
                    )

                if search_res.get("blocked"):
                    blocked_count += 1
                    self.db.add_rejected_deal(
                        asin="SEARCH",
                        product_name=rule["name"],
                        reason_code="SCRAPE_BLOCKED",
                        reason_detail=search_res.get("error") or "Amazon arama sayfası kısıtlandı.",
                        rule_id=rule["id"],
                        rule_name=rule["name"],
                    )
                    continue

                cards = search_res.get("items") or []
                promising: list[dict] = []
                for card in cards:
                    if card["asin"] in checked_asins:
                        continue
                    ok_pre, pre_reason = self._stage1_quick_filter(card, rule)
                    if not ok_pre:
                        rejected_count += 1
                        self.db.add_rejected_deal(
                            asin=card["asin"],
                            product_name=card["title"],
                            reason_code="WRONG_CATEGORY_ACCESSORY"
                            if "kelime" in pre_reason or "aksesuar" in pre_reason
                            else "PRICE_OUT_OF_RANGE",
                            reason_detail=pre_reason,
                            url=card["url"],
                            rule_id=rule["id"],
                            rule_name=rule["name"],
                            amazon_price=card.get("search_price"),
                        )
                        continue
                    promising.append(card)

                # En umut verici adayları (fiyatı düşük / indirimli olanlar önce) Stage-2'ye al
                promising.sort(
                    key=lambda c: (
                        0 if (c.get("search_orig_price") and c.get("search_price")) else 1,
                        c.get("search_price") or 9999999.0,
                    )
                )

                for card in promising[:MAX_STAGE2_CANDIDATES_PER_RULE]:
                    if self._stop_event.is_set():
                        break
                    asin = card["asin"]
                    checked_asins.add(asin)

                    amz_data = amazon_scraper.fetch_product_page(
                        amz_session,
                        asin,
                        prefer_depo=is_depo_rule,
                    )
                    if amz_data.get("blocked"):
                        blocked_count += 1
                        self.db.add_rejected_deal(
                            asin=asin,
                            product_name=card["title"],
                            reason_code="SCRAPE_BLOCKED",
                            reason_detail=amz_data.get("error") or "Amazon Stage-2 erişim kısıtı.",
                            url=card["url"],
                            rule_id=rule["id"],
                            rule_name=rule["name"],
                        )
                        # Bu kural için Amazon'u daha fazla zorlama
                        break

                    if not amz_data.get("ok"):
                        continue

                    # Stage-2 kategori & anti-aksesuar & bütçe doğrulaması
                    valid, v_code, v_detail = amazon_scraper.validate_product_against_rule(
                        amz_data,
                        rule,
                        require_depo_offer=is_depo_rule,
                    )
                    if not valid:
                        rejected_count += 1
                        self.db.add_rejected_deal(
                            asin=asin,
                            product_name=amz_data.get("title") or card["title"],
                            reason_code=v_code,
                            reason_detail=v_detail,
                            url=amz_data["url"],
                            rule_id=rule["id"],
                            rule_name=rule["name"],
                            amazon_price=amz_data.get("price"),
                        )
                        continue

                    # Akakçe piyasa kıyaslaması
                    ak_data = akakce_scraper.lookup_akakce_market(
                        title=amz_data["title"],
                        amazon_price=amz_data["price"],
                        category_hint=rule["name"],
                        session=ak_session,
                    )
                    if ak_data.get("blocked"):
                        blocked_count += 1

                    existing = self.db.get_product_by_asin(asin)
                    payload, decision = self._evaluate_and_pack_product(
                        existing=existing,
                        amz_data=amz_data,
                        ak_data=ak_data,
                        target_price=float(existing["target_price"]) if existing else 0.0,
                        category_tag=rule["name"][:32],
                        source_type="depo" if is_depo_rule else "search",
                        rule=rule,
                    )

                    if decision.should_notify:
                        saved = self.db.upsert_product(payload)
                        self.db.add_price_history(
                            product_id=saved["id"],
                            asin=saved["asin"],
                            amazon_price=saved["current_amazon_price"],
                            amazon_orig_price=saved["amazon_orig_price"],
                            akakce_min_price=saved["akakce_min_price"],
                            akakce_competitor_min_price=saved["akakce_competitor_min_price"],
                            akakce_min_store=saved["akakce_competitor_min_store"] or saved["akakce_min_store"],
                            seller=saved["current_seller"],
                            in_stock=saved["in_stock"],
                            deal_score=saved["deal_score"],
                        )
                        if self._dispatch_notification(saved, decision):
                            alerts_sent += 1
                    else:
                        rejected_count += 1
                        self.db.add_rejected_deal(
                            asin=asin,
                            product_name=amz_data["title"],
                            reason_code=decision.rejection_code or "THRESHOLD_NOT_MET",
                            reason_detail=decision.rejection_detail or decision.deal_reason,
                            url=amz_data["url"],
                            rule_id=rule["id"],
                            rule_name=rule["name"],
                            amazon_price=amz_data.get("price"),
                            market_ref_price=decision.market_ref_price,
                            market_store=decision.market_ref_store,
                        )
                        # Soğuma aşamasındaki geçerli fırsatlar varsa ürün kaydını güncel tut
                        if decision.rejection_code == "COOLDOWN_24H" and existing:
                            self.db.upsert_product(payload)

                    if self._stop_event.wait(random.uniform(1.0, 2.2)):
                        break

            status_txt = "Kısmi (Erişim Kısıtı)" if blocked_count > 0 else "Tamamlandı"
            summary = (
                f"{checked_products} ürün, {checked_rules} kural tarandı | "
                f"{alerts_sent} bildirim, {rejected_count} elendi"
            )
            if blocked_count > 0:
                summary += f" | {blocked_count} erişim kısıtı atlandı"

            self.db.set_state("last_scan_status", status_txt)
            self.db.set_state("last_scan_summary", summary)
            self.db.set_state("last_scan_finished_at", now_iso())
            self.db.increment_state_int("total_scans", 1)
            logger.info("Tam tarama tamamlandı: %s", summary)

            return {
                "ok": True,
                "started": True,
                "checked_products": checked_products,
                "checked_rules": checked_rules,
                "alerts_sent": alerts_sent,
                "rejected_count": rejected_count,
                "blocked_count": blocked_count,
                "summary": summary,
            }
        except Exception as exc:
            logger.exception("Tam tarama kritik hatası: %s", exc)
            self.db.set_state("last_scan_status", "Hata")
            self.db.set_state("last_scan_summary", f"Tarama hatası: {exc}")
            self.db.set_state("last_scan_finished_at", now_iso())
            return {"ok": False, "started": True, "error": str(exc)}
        finally:
            self.db.set_state("is_scanning", "0")
            self._scan_lock.release()
