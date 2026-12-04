"""Akıllı Fırsat Hakemi: Sahte indirim, ufak oynama, telefon eşiği ve 24 saat soğuma motoru."""

from __future__ import annotations

from dataclasses import dataclass

import config
from scrapers import fold_tr


@dataclass
class DealDecision:
    should_notify: bool
    alert_type: str  # "", "price_error", "market_deal", "target_hit", "depo_deal"
    deal_score: int  # 0..100
    deal_verdict: str
    deal_reason: str
    rejection_code: str
    rejection_detail: str
    market_ref_price: float | None
    market_ref_store: str
    market_diff_tl: float
    market_diff_pct: float
    is_price_error: bool


def _fmt_tl(val: float | None) -> str:
    if val is None:
        return "—"
    s = f"{val:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".") + " TL"


def _compute_deal_score(
    amazon_price: float,
    market_ref_price: float | None,
    market_diff_pct: float,
    lowest_seen_price: float | None,
    target_price: float,
    seller: str,
) -> int:
    """0–100 arası Akıllı Fırsat Puanı hesaplar."""
    score = 10  # Stokta olması -> 10 puan

    # Güvenilir satıcı puanı (0..10)
    sf = fold_tr(seller)
    if "amazon.com.tr" in sf or "amazon depo" in sf or sf == "amazon":
        score += 10
    elif any(
        b in sf
        for b in (
            "vatan",
            "teknosa",
            "mediamarkt",
            "apple",
            "samsung",
            "logitech",
            "sony",
            "hepsiburada",
            "msi",
            "asus",
            "pt teknoloji",
            "gurgencler",
            "troy",
        )
    ):
        score += 8
    elif sf:
        score += 5
    else:
        score += 3

    # Dip fiyata yakınlık (0..20)
    if lowest_seen_price is None or lowest_seen_price <= 0 or amazon_price <= lowest_seen_price:
        score += 20
    else:
        above_dip_pct = ((amazon_price - lowest_seen_price) / lowest_seen_price) * 100.0
        if above_dip_pct <= 2.0:
            score += 16
        elif above_dip_pct <= 5.0:
            score += 12
        elif above_dip_pct <= 10.0:
            score += 7
        else:
            score += 2

    # Hedef fiyat uyumu (0..15)
    if target_price and target_price > 0:
        if amazon_price <= target_price:
            score += 15
        elif amazon_price <= target_price * 1.05:
            score += 8
        elif amazon_price <= target_price * 1.12:
            score += 4
        else:
            score += 1
    else:
        score += 7

    # Piyasa kıyaslama farkı (0..45)
    if market_ref_price and market_ref_price > 0:
        if market_diff_pct >= 25.0:
            score += 45
        elif market_diff_pct >= 15.0:
            score += 40
        elif market_diff_pct >= 10.0:
            score += 34
        elif market_diff_pct >= 6.0:
            score += 27
        elif market_diff_pct >= 3.0:
            score += 19
        elif market_diff_pct >= 0.0:
            score += 10
        else:
            score += 0
    else:
        score += 15

    final_score = max(0, min(100, int(round(score))))
    # Piyasadan pahalı ürün asla 34 puanı geçemez
    if market_ref_price and market_ref_price > 0 and amazon_price > market_ref_price * 1.005:
        final_score = min(final_score, 34)
    return final_score


def evaluate_deal(
    amazon_price: float | None,
    in_stock: bool,
    competitor_min_price: float | None = None,
    akakce_min_price: float | None = None,
    competitor_min_store: str = "",
    akakce_min_store: str = "",
    target_price: float = 0.0,
    lowest_seen_price: float | None = None,
    previous_price: float | None = None,
    seller: str = "",
    is_phone_rule: bool = False,
    is_depo: bool = False,
    min_discount_tl: float = config.DEFAULT_MIN_DISCOUNT_TL,
    min_discount_pct: float = config.DEFAULT_MIN_DISCOUNT_PCT,
    last_notified_price: float | None = None,
    hours_since_last_notification: float | None = None,
    source_type: str = "manual",
) -> DealDecision:
    """Amazon fiyatını Türkiye piyasası, tarihsel dip ve kurallarla kıyaslayıp nihai kararı verir."""

    # 1. Stok / fiyat kontrolü
    if not in_stock or amazon_price is None or float(amazon_price) <= 0:
        return DealDecision(
            should_notify=False,
            alert_type="",
            deal_score=0,
            deal_verdict="Stokta Yok",
            deal_reason="Ürün şu anda stokta değil veya geçerli Amazon fiyatı okunamadı.",
            rejection_code="OUT_OF_STOCK",
            rejection_detail="Ürün stokta değil veya geçerli Amazon fiyatı yok.",
            market_ref_price=competitor_min_price or akakce_min_price,
            market_ref_store=competitor_min_store or akakce_min_store or "",
            market_diff_tl=0.0,
            market_diff_pct=0.0,
            is_price_error=False,
        )

    amz_price = round(float(amazon_price), 2)
    tgt_price = round(float(target_price or 0.0), 2)

    # 2. Piyasa referans fiyatı (Amazon hariç en ucuz rakip öncelikli, yoksa Akakçe en ucuz)
    if competitor_min_price is not None and float(competitor_min_price) > 0:
        market_ref_price = round(float(competitor_min_price), 2)
        market_ref_store = competitor_min_store or "Rakip Mağaza"
    elif akakce_min_price is not None and float(akakce_min_price) > 0:
        market_ref_price = round(float(akakce_min_price), 2)
        market_ref_store = akakce_min_store or "Akakçe En Ucuz"
    else:
        market_ref_price = None
        market_ref_store = ""

    if market_ref_price:
        market_diff_tl = round(market_ref_price - amz_price, 2)
        market_diff_pct = round((market_diff_tl / market_ref_price) * 100.0, 2)
    else:
        market_diff_tl = 0.0
        market_diff_pct = 0.0

    deal_score = _compute_deal_score(
        amazon_price=amz_price,
        market_ref_price=market_ref_price,
        market_diff_pct=market_diff_pct,
        lowest_seen_price=lowest_seen_price,
        target_price=tgt_price,
        seller=seller,
    )

    # 3. Piyasadan Pahalı / Sahte İndirim Koruması
    if market_ref_price and amz_price > market_ref_price * 1.005:
        over_tl = round(amz_price - market_ref_price, 2)
        detail = (
            f"Amazon fiyatı ({_fmt_tl(amz_price)}), Türkiye en ucuz rakip fiyatından "
            f"({_fmt_tl(market_ref_price)} - {market_ref_store}) {_fmt_tl(over_tl)} daha pahalı."
        )
        return DealDecision(
            should_notify=False,
            alert_type="",
            deal_score=deal_score,
            deal_verdict="Piyasadan Pahalı",
            deal_reason=detail,
            rejection_code="FAKE_DISCOUNT_ABOVE_MARKET",
            rejection_detail=detail,
            market_ref_price=market_ref_price,
            market_ref_store=market_ref_store,
            market_diff_tl=market_diff_tl,
            market_diff_pct=market_diff_pct,
            is_price_error=False,
        )

    # 4. Acil / Fiyat Hatası Alarmı tespiti
    is_price_error = False
    if market_ref_price and (
        (market_diff_pct >= config.PRICE_ERROR_MIN_PCT and market_diff_tl >= config.PRICE_ERROR_MIN_TL)
        or (
            market_ref_price >= config.PRICE_ERROR_HIGH_BASE
            and market_diff_pct >= config.PRICE_ERROR_HIGH_MIN_PCT
            and market_diff_tl >= config.PRICE_ERROR_HIGH_MIN_TL
        )
    ):
        is_price_error = True
        deal_score = max(deal_score, 92)

    # 24 saat soğuma kontrol yardımcısı
    def _apply_cooldown(
        alert_type: str,
        verdict: str,
        reason: str,
        price_err: bool = False,
    ) -> DealDecision:
        if (
            last_notified_price is not None
            and hours_since_last_notification is not None
            and hours_since_last_notification < config.COOLDOWN_HOURS
        ):
            retrigger_drop = max(
                config.COOLDOWN_RETRIGGER_MIN_TL,
                round(float(last_notified_price) * (config.COOLDOWN_RETRIGGER_MIN_PCT / 100.0), 2),
            )
            further_drop = round(float(last_notified_price) - amz_price, 2)
            # Yeni bir acil fiyat hatası mevcut bildirilenden daha ucuzsa veya derin düşüş varsa geç
            can_bypass = (further_drop >= retrigger_drop) or (price_err and further_drop >= 1.0)
            if not can_bypass:
                cd_detail = (
                    f"Son 24 saat içinde {_fmt_tl(last_notified_price)} fiyatıyla bildirim gönderildi "
                    f"({hours_since_last_notification:.1f} saat önce). Tekrar bildirim için en az "
                    f"{_fmt_tl(retrigger_drop)} daha düşmesi gerekiyor."
                )
                return DealDecision(
                    should_notify=False,
                    alert_type="",
                    deal_score=deal_score,
                    deal_verdict="⏳ 24 Saat Soğuma",
                    deal_reason=cd_detail,
                    rejection_code="COOLDOWN_24H",
                    rejection_detail=cd_detail,
                    market_ref_price=market_ref_price,
                    market_ref_store=market_ref_store,
                    market_diff_tl=market_diff_tl,
                    market_diff_pct=market_diff_pct,
                    is_price_error=price_err,
                )

        return DealDecision(
            should_notify=True,
            alert_type=alert_type,
            deal_score=deal_score,
            deal_verdict=verdict,
            deal_reason=reason,
            rejection_code="",
            rejection_detail="",
            market_ref_price=market_ref_price,
            market_ref_store=market_ref_store,
            market_diff_tl=market_diff_tl,
            market_diff_pct=market_diff_pct,
            is_price_error=price_err,
        )

    # Acil fiyat hatası doğrudan soğuma filtresine gider
    if is_price_error:
        reason = (
            f"Türkiye en ucuz piyasa fiyatının ({_fmt_tl(market_ref_price)} - {market_ref_store}) "
            f"{_fmt_tl(market_diff_tl)} (%{market_diff_pct:.1f}) altında! Olası fiyat hatası / süper fırsat."
        )
        return _apply_cooldown(
            alert_type="price_error",
            verdict="🚨 Acil / Fiyat Hatası",
            reason=reason,
            price_err=True,
        )

    # 5. Piyasa fiyatı mevcutken değerlendirme
    if market_ref_price:
        # Telefon Özel Kuralı (50.000 TL üstü >= 5.000 TL, altı >= 2.000 TL)
        # Üst segment telefonlarda (örn. 175.000 TL -> 170.000 TL = 5.000 TL / %2.86)
        # yüzdelik %3 eşiğine takılmadan kullanıcının TL kuralını uygular;
        # eşik altındakiler zaten PHONE_THRESHOLD_NOT_MET ile kesin olarak elenir.
        if is_phone_rule:
            base_price = max(
                amz_price,
                market_ref_price,
                float(previous_price or 0.0),
                float(lowest_seen_price or 0.0),
            )
            required_phone_tl = (
                config.PHONE_HIGH_MIN_DISCOUNT_TL
                if base_price >= config.PHONE_HIGH_BASE_PRICE
                else config.PHONE_LOW_MIN_DISCOUNT_TL
            )
            if market_diff_tl < required_phone_tl:
                detail = (
                    f"Telefon özel kuralı: {_fmt_tl(base_price)} segmentinde gerçek indirim "
                    f"en az {_fmt_tl(required_phone_tl)} olmalı (mevcut fark: {_fmt_tl(market_diff_tl)})."
                )
                return DealDecision(
                    should_notify=False,
                    alert_type="",
                    deal_score=deal_score,
                    deal_verdict="Telefon Eşiği Altında",
                    deal_reason=detail,
                    rejection_code="PHONE_THRESHOLD_NOT_MET",
                    rejection_detail=detail,
                    market_ref_price=market_ref_price,
                    market_ref_store=market_ref_store,
                    market_diff_tl=market_diff_tl,
                    market_diff_pct=market_diff_pct,
                    is_price_error=False,
                )

            alert_t = "depo_deal" if is_depo else "market_deal"
            verdict = "📦 Amazon Depo Telefon Fırsatı" if is_depo else "🔥 Gerçek Piyasa Altı Telefon"
            reason = (
                f"Türkiye en ucuz fiyattan ({_fmt_tl(market_ref_price)} - {market_ref_store}) "
                f"{_fmt_tl(market_diff_tl)} (%{market_diff_pct:.1f}) daha ucuz; telefon özel eşiğini geçti."
            )
            return _apply_cooldown(alert_t, verdict, reason)

        # 50–300 TL ufak oynama koruması (KESİN ENGEL)
        if market_diff_tl < config.SMALL_FLUCTUATION_TL or market_diff_pct < config.SMALL_FLUCTUATION_PCT:
            detail = (
                f"Piyasa altı fark ({_fmt_tl(market_diff_tl)} / %{market_diff_pct:.1f}) "
                f"ufak oynama sınırının ({_fmt_tl(config.SMALL_FLUCTUATION_TL)} ve %{config.SMALL_FLUCTUATION_PCT:.0f}) altında."
            )
            return DealDecision(
                should_notify=False,
                alert_type="",
                deal_score=deal_score,
                deal_verdict="Ufak Fiyat Farkı",
                deal_reason=detail,
                rejection_code="SMALL_FLUCTUATION",
                rejection_detail=detail,
                market_ref_price=market_ref_price,
                market_ref_store=market_ref_store,
                market_diff_tl=market_diff_tl,
                market_diff_pct=market_diff_pct,
                is_price_error=False,
            )

        # Manuel ürün hedef fiyat eşleşmesi (piyasa altı + >=350 TL ve >=%3 şartı yukarıda doğrulandı)
        if source_type == "manual" and tgt_price > 0 and amz_price <= tgt_price:
            reason = (
                f"Hedef fiyatınız ({_fmt_tl(tgt_price)}) yakalandı ve Türkiye piyasasının "
                f"({_fmt_tl(market_ref_price)} - {market_ref_store}) {_fmt_tl(market_diff_tl)} "
                f"(%{market_diff_pct:.1f}) altında!"
            )
            return _apply_cooldown("target_hit", "🎯 Hedef Fiyat & Piyasa Altı", reason)

        # Genel anlamlı indirim eşiği (Yüzde + TL)
        req_tl = max(config.SMALL_FLUCTUATION_TL, float(min_discount_tl or config.DEFAULT_MIN_DISCOUNT_TL))
        req_pct = max(config.SMALL_FLUCTUATION_PCT, float(min_discount_pct or config.DEFAULT_MIN_DISCOUNT_PCT))

        if market_diff_tl >= req_tl and market_diff_pct >= req_pct:
            alert_t = "depo_deal" if is_depo else "market_deal"
            verdict = "📦 Amazon Depo Fırsatı" if is_depo else "🔥 Gerçek Piyasa Altı Fırsat"
            reason = (
                f"Türkiye en ucuz fiyattan ({_fmt_tl(market_ref_price)} - {market_ref_store}) "
                f"{_fmt_tl(market_diff_tl)} (%{market_diff_pct:.1f}) daha ucuz!"
            )
            return _apply_cooldown(alert_t, verdict, reason)

        detail = (
            f"Piyasa altı fark ({_fmt_tl(market_diff_tl)} / %{market_diff_pct:.1f}), "
            f"kural eşiğinin ({_fmt_tl(req_tl)} ve %{req_pct:.1f}) altında kaldı."
        )
        return DealDecision(
            should_notify=False,
            alert_type="",
            deal_score=deal_score,
            deal_verdict="İndirim Yetersiz",
            deal_reason=detail,
            rejection_code="THRESHOLD_NOT_MET",
            rejection_detail=detail,
            market_ref_price=market_ref_price,
            market_ref_store=market_ref_store,
            market_diff_tl=market_diff_tl,
            market_diff_pct=market_diff_pct,
            is_price_error=False,
        )

    # 6. Akakçe piyasa verisi bulunamayan durumlar (sadece güçlü hedef fiyat veya derin tarihsel dip)
    hist_ref = lowest_seen_price if (lowest_seen_price and float(lowest_seen_price) > 0) else previous_price
    hist_drop_tl = round(float(hist_ref) - amz_price, 2) if (hist_ref and float(hist_ref) > amz_price) else 0.0
    hist_drop_pct = round((hist_drop_tl / float(hist_ref)) * 100.0, 2) if (hist_ref and hist_drop_tl > 0) else 0.0

    if is_phone_rule:
        base_price = max(amz_price, float(hist_ref or 0.0))
        required_phone_tl = (
            config.PHONE_HIGH_MIN_DISCOUNT_TL
            if base_price >= config.PHONE_HIGH_BASE_PRICE
            else config.PHONE_LOW_MIN_DISCOUNT_TL
        )
        if hist_drop_tl >= required_phone_tl and hist_drop_pct >= 8.0:
            reason = (
                f"Piyasa verisi bulunamadı ancak ürün tarihsel dibinden {_fmt_tl(hist_drop_tl)} "
                f"(%{hist_drop_pct:.1f}) daha düşük!"
            )
            return _apply_cooldown("depo_deal" if is_depo else "market_deal", "📉 Yeni Tarihi Dip", reason)
        if source_type == "manual" and tgt_price > 0 and amz_price <= tgt_price:
            reason = f"Piyasa verisi yok ancak belirlediğiniz hedef fiyata ({_fmt_tl(tgt_price)}) ulaştı."
            return _apply_cooldown("target_hit", "🎯 Hedef Fiyata Ulaştı", reason)
        detail = "Akakçe piyasa verisi bulunamadı ve telefon özel tarihsel düşüş eşiği karşılanmadı."
        return DealDecision(
            should_notify=False,
            alert_type="",
            deal_score=deal_score,
            deal_verdict="Piyasa Verisi Yok",
            deal_reason=detail,
            rejection_code="PHONE_THRESHOLD_NOT_MET",
            rejection_detail=detail,
            market_ref_price=None,
            market_ref_store="",
            market_diff_tl=0.0,
            market_diff_pct=0.0,
            is_price_error=False,
        )

    if source_type == "manual" and tgt_price > 0 and amz_price <= tgt_price:
        reason = f"Akakçe eşleşmesi yok ancak hedef fiyatınız ({_fmt_tl(tgt_price)}) yakalandı!"
        return _apply_cooldown("target_hit", "🎯 Hedef Fiyata Ulaştı", reason)

    if hist_ref and hist_drop_tl >= max(500.0, round(float(hist_ref) * 0.08, 2)):
        reason = (
            f"Piyasa eşleşmesi yok ancak bilinen en dip fiyatın ({_fmt_tl(float(hist_ref))}) "
            f"{_fmt_tl(hist_drop_tl)} (%{hist_drop_pct:.1f}) altına düştü!"
        )
        return _apply_cooldown("depo_deal" if is_depo else "market_deal", "📉 Yeni Tarihi Dip", reason)

    if hist_drop_tl > 0 and (hist_drop_tl < config.SMALL_FLUCTUATION_TL or hist_drop_pct < config.SMALL_FLUCTUATION_PCT):
        detail = f"Piyasa verisi yok ve geçmiş düşüş ({_fmt_tl(hist_drop_tl)}) ufak oynama sınırında."
        return DealDecision(
            should_notify=False,
            alert_type="",
            deal_score=deal_score,
            deal_verdict="Ufak Fiyat Farkı",
            deal_reason=detail,
            rejection_code="SMALL_FLUCTUATION",
            rejection_detail=detail,
            market_ref_price=None,
            market_ref_store="",
            market_diff_tl=0.0,
            market_diff_pct=0.0,
            is_price_error=False,
        )

    detail = "Akakçe piyasa verisi bulunamadı; bildirim için hedef fiyat veya güçlü tarihsel dip düşüşü bekleniyor."
    return DealDecision(
        should_notify=False,
        alert_type="",
        deal_score=deal_score,
        deal_verdict="Piyasa Verisi Yok",
        deal_reason=detail,
        rejection_code="NO_MARKET_DATA",
        rejection_detail=detail,
        market_ref_price=None,
        market_ref_store="",
        market_diff_tl=0.0,
        market_diff_pct=0.0,
        is_price_error=False,
    )
