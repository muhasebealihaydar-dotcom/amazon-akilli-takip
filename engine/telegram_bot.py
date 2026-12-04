"""Telegram bildirim gönderici ve uzaktan komut kontrolcüsü (long polling)."""

from __future__ import annotations

import html
import logging
import re
import threading
import time
from typing import Any

import requests

import config
from engine.arbiter import DealDecision
from scrapers import parse_tr_price

logger = logging.getLogger("akilli_takip.telegram")


def format_tl(amount: float | None) -> str:
    if amount is None:
        return "—"
    s = f"{float(amount):,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".") + " TL"


def esc(text: Any) -> str:
    return html.escape(str(text or ""))


def send_message(
    text: str,
    chat_id: str | None = None,
    token: str | None = None,
    disable_web_page_preview: bool = False,
) -> tuple[bool, str]:
    """Telegram'a HTML biçimli UTF-8 Türkçe mesaj gönderir."""
    tok = (token or config.TELEGRAM_TOKEN or "").strip()
    cid = str(chat_id if chat_id is not None else config.CHAT_ID).strip()
    if not tok or not cid:
        return False, "Telegram token veya chat_id yapılandırılmamış."

    url = f"https://api.telegram.org/bot{tok}/sendMessage"
    payload = {
        "chat_id": cid,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": disable_web_page_preview,
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        data = resp.json() if resp.content else {}
        if resp.status_code == 200 and data.get("ok"):
            return True, ""
        err = data.get("description") or f"HTTP {resp.status_code}"
        logger.warning("Telegram mesaj gönderim hatası: %s", err)
        return False, str(err)
    except Exception as exc:
        logger.warning("Telegram bağlantı hatası: %s", exc)
        return False, str(exc)


def format_deal_message(product: dict, decision: DealDecision) -> str:
    """Hakem kararına göre net, okunaklı ve emojili Türkçe Telegram fırsat mesajı üretir."""
    headers = {
        "price_error": "🚨🚨 <b>ACİL FİYAT HATASI ALARMI!</b> 🚨🚨",
        "depo_deal": "📦 <b>AMAZON DEPO GERÇEK FIRSAT</b>",
        "target_hit": "🎯 <b>HEDEF FİYAT &amp; PİYASA ALTI FIRSAT</b>",
        "market_deal": "🔥 <b>GERÇEK PİYASA ALTI FIRSAT</b>",
    }
    header = headers.get(decision.alert_type, "🔥 <b>GERÇEK PİYASA ALTI FIRSAT</b>")

    name = esc(product.get("name") or product.get("title") or product.get("asin"))
    amz_price = product.get("current_amazon_price")
    if amz_price is None:
        amz_price = product.get("price")
    seller = esc(product.get("current_seller") or product.get("seller") or "Belirtilmemiş")
    cond = esc(product.get("condition_label") or "Yeni")
    lowest = product.get("lowest_seen_price")
    target = product.get("target_price") or 0.0
    amz_url = product.get("url") or f"https://www.amazon.com.tr/dp/{product.get('asin', '')}"
    akakce_url = product.get("akakce_url") or ""

    lines = [
        header,
        "",
        f"🏷️ <b>{name}</b>",
        f"🛒 <b>Amazon Fiyatı:</b> <code>{format_tl(amz_price)}</code> ({cond})",
    ]

    if decision.market_ref_price:
        store_label = f" ({esc(decision.market_ref_store)})" if decision.market_ref_store else ""
        lines.append(
            f"📊 <b>Türkiye En Ucuz (Akakçe):</b> <code>{format_tl(decision.market_ref_price)}</code>{store_label}"
        )
        lines.append(
            f"💰 <b>Gerçek Tasarruf:</b> <b>{format_tl(decision.market_diff_tl)}</b> (<b>%{decision.market_diff_pct:.1f}</b> piyasa altı)"
        )
    else:
        lines.append("📊 <b>Türkiye En Ucuz (Akakçe):</b> Eşleşme yok (tarihsel dip / hedef alarmı)")

    if lowest:
        lines.append(f"📉 <b>Görülen En Dip:</b> {format_tl(lowest)}")
    if target and float(target) > 0:
        lines.append(f"🎯 <b>Hedef Fiyatınız:</b> {format_tl(float(target))}")

    lines.append(f"🏪 <b>Satıcı:</b> {seller}")
    lines.append(f"⭐ <b>Akıllı Fırsat Puanı:</b> <b>{decision.deal_score}/100</b>")
    if decision.deal_reason:
        lines.append(f"⚖️ <i>{esc(decision.deal_reason)}</i>")

    link_parts = [f'<a href="{esc(amz_url)}">🛒 Amazon\'da Gör</a>']
    if akakce_url:
        link_parts.append(f'<a href="{esc(akakce_url)}">📊 Akakçe\'de Kıyasla</a>')
    lines.append("")
    lines.append("  |  ".join(link_parts))

    return "\n".join(lines)


def parse_telegram_command(text: str | None) -> tuple[str, str]:
    """'/komut@BotAdi argümanlar' metnini ('/komut', 'argümanlar') şeklinde ayrıştırır."""
    if not text:
        return "", ""
    s = text.strip()
    if not s.startswith("/"):
        return "", ""
    parts = s.split(maxsplit=1)
    raw_cmd = parts[0]
    args = parts[1].strip() if len(parts) > 1 else ""
    cmd = raw_cmd.split("@", 1)[0].lower()
    return cmd, args


def handle_command(
    command: str,
    args: str,
    db: Any,
    scanner: Any,
    allow_async_scan: bool = True,
) -> str:
    """Telegram uzaktan komutlarını işler ve yanıt metnini döndürür."""
    cmd = (command or "").strip().lower()

    if cmd in ("/start", "/yardim", "/help"):
        return (
            "🤖 <b>Akıllı Amazon Türkiye Fırsat Botu</b>\n\n"
            "Kullanabileceğiniz uzaktan komutlar:\n"
            "• <code>/ekle &lt;amazon_linki&gt; [hedef_fiyat]</code> — Yeni ürün ekler ve anında Amazon + Akakçe fiyatını çeker\n"
            "• <code>/liste</code> — Takip listenizi ve güncel fiyatları özetler\n"
            "• <code>/durum</code> — Canlı bot, son tarama ve elenen sahte indirim durumu\n"
            "• <code>/tara</code> — Anlık tam tarama başlatır\n"
            "• <code>/sustur</code> — Fırsat bildirimlerini susturur (komutlar çalışmaya devam eder)\n"
            "• <code>/devam</code> — Fırsat bildirimlerini tekrar açar\n"
            "• <code>/yardim</code> — Bu yardım mesajını gösterir\n\n"
            "💡 Örnek: <code>/ekle https://www.amazon.com.tr/dp/B0FHHV6CQK 4800</code>"
        )

    if cmd == "/sustur":
        db.set_state("is_muted", "1")
        return (
            "🔕 <b>Fırsat bildirimleri susturuldu.</b>\n"
            "Arka plan takibi ve uzaktan komutlar çalışmaya devam eder.\n"
            "Bildirimleri yeniden açmak için <code>/devam</code> yazabilirsiniz."
        )

    if cmd == "/devam":
        db.set_state("is_muted", "0")
        return "🔔 <b>Fırsat bildirimleri tekrar açıldı.</b> Gerçek piyasa altı fırsatlar anında bildirilecek."

    if cmd == "/durum":
        state = db.get_all_state()
        counts = db.get_dashboard_counts()
        muted_txt = "🔕 Susturuldu" if state.get("is_muted") == "1" else "🔔 Aktif"
        scan_txt = "🔄 Şu an taranıyor" if state.get("is_scanning") == "1" else "✅ Hazır"
        interval_sec = int(state.get("scan_interval_seconds") or config.DEFAULT_SCAN_INTERVAL)
        last_fin = state.get("last_scan_finished_at") or "Henüz yok"
        last_sum = state.get("last_scan_summary") or "—"
        return (
            "📊 <b>Bot Canlı Durum Özeti</b>\n\n"
            f"• <b>Tarama Motoru:</b> {scan_txt}\n"
            f"• <b>Bildirim Durumu:</b> {muted_txt}\n"
            f"• <b>Tarama Aralığı:</b> {interval_sec // 60} dk ({interval_sec} sn)\n"
            f"• <b>Aktif Ürün / Kural:</b> {counts['active_products_count']} ürün / {counts['active_rules_count']} kural\n"
            f"• <b>Son 24 Saat Bildirim:</b> {counts['alerts_24h_count']} (Toplam: {counts['alerts_total_count']})\n"
            f"• <b>Elenen Sahte / Gürültü:</b> {counts['rejected_fake_count']} (Toplam elenen: {counts['rejected_total_count']})\n"
            f"• <b>Son Tarama:</b> {esc(last_fin)}\n"
            f"• <b>Son Özet:</b> {esc(last_sum)}"
        )

    if cmd == "/tara":
        if not allow_async_scan:
            return "⏳ Tarama komutu alındı, tarama şimdi başlatılıyor..."
        started = scanner.trigger_scan_async(trigger="telegram")
        if started:
            return "🔎 <b>Anlık tarama başlatıldı!</b> Ürünler ve kurallar Amazon + Akakçe üzerinden kontrol ediliyor."
        return "⏳ <b>Tarama zaten devam ediyor.</b> Kısa süre sonra tamamlandığında <code>/durum</code> ile özeti görebilirsiniz."

    if cmd == "/liste":
        products = db.list_products(source_type="manual", only_active=True)
        if not products:
            return "📋 Takip listenizde henüz aktif ürün yok. <code>/ekle &lt;link&gt; [hedef]</code> ile ekleyebilirsiniz."
        lines = ["📋 <b>Aktif Manuel Takip Listesi</b>", ""]
        for i, p in enumerate(products[:20], start=1):
            amz = format_tl(p.get("current_amazon_price"))
            mkt_p = p.get("akakce_competitor_min_price") or p.get("akakce_min_price")
            mkt_s = p.get("akakce_competitor_min_store") or p.get("akakce_min_store") or ""
            mkt = f"{format_tl(mkt_p)}" + (f" ({esc(mkt_s)})" if mkt_s and mkt_p else "")
            tgt = format_tl(p["target_price"]) if p.get("target_price") else "Belirlenmedi"
            lines.append(
                f"{i}. <b>{esc(p['name'][:65])}</b>\n"
                f"   🛒 Amazon: <code>{amz}</code> | 📊 Piyasa: {mkt}\n"
                f"   🎯 Hedef: {tgt} | ⭐ Puan: {p.get('deal_score', 0)}/100 ({esc(p.get('deal_verdict', ''))})"
            )
        return "\n".join(lines)

    if cmd == "/ekle":
        if not args:
            return (
                "⚠️ Lütfen bir Amazon ürün linki veya ASIN yazın.\n"
                "Örnek: <code>/ekle https://www.amazon.com.tr/dp/B0FHHV6CQK 4800</code>"
            )
        parts = args.split()
        link = parts[0]
        target_price = 0.0
        if len(parts) >= 2:
            parsed_tgt = parse_tr_price(" ".join(parts[1:]))
            if parsed_tgt and parsed_tgt > 0:
                target_price = parsed_tgt

        try:
            product, warning = scanner.add_or_refresh_product_by_url(
                url=link,
                target_price=target_price,
            )
        except ValueError as exc:
            return f"❌ <b>Ürün eklenemedi:</b> {esc(str(exc))}"
        except Exception as exc:
            logger.exception("/ekle komut hatası")
            return f"❌ <b>Beklenmeyen hata:</b> {esc(str(exc))}"

        mkt_p = product.get("akakce_competitor_min_price") or product.get("akakce_min_price")
        mkt_s = product.get("akakce_competitor_min_store") or product.get("akakce_min_store") or ""
        mkt_txt = f"{format_tl(mkt_p)} ({esc(mkt_s)})" if mkt_p else "Eşleşme bulunamadı"
        tgt_txt = format_tl(product["target_price"]) if product.get("target_price") else "Belirlenmedi"

        resp_lines = [
            "✅ <b>Ürün Takip Listesine Eklendi / Güncellendi</b>",
            "",
            f"🏷️ <b>{esc(product['name'])}</b>",
            f"🛒 <b>Amazon:</b> <code>{format_tl(product.get('current_amazon_price'))}</code>",
            f"📊 <b>Türkiye En Ucuz:</b> {mkt_txt}",
            f"🎯 <b>Hedef Fiyat:</b> {tgt_txt}",
            f"⭐ <b>Fırsat Puanı:</b> {product.get('deal_score', 0)}/100 — {esc(product.get('deal_verdict', ''))}",
            f'🔗 <a href="{esc(product["url"])}">Amazon Sayfası</a>',
        ]
        if warning:
            resp_lines.append(f"⚠️ <i>Not: {esc(warning)}</i>")
        return "\n".join(resp_lines)

    return "❓ Bilinmeyen komut. Kullanılabilir komutları görmek için <code>/yardim</code> yazın."


class TelegramRemoteController:
    """Arka plan daemon thread'i üzerinde Telegram getUpdates long polling çalıştırır."""

    def __init__(
        self,
        db: Any,
        scanner: Any,
        token: str | None = None,
        chat_id: str | None = None,
    ) -> None:
        self.db = db
        self.scanner = scanner
        self.token = (token or config.TELEGRAM_TOKEN or "").strip()
        self.chat_id = str(chat_id if chat_id is not None else config.CHAT_ID).strip()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.token:
            logger.warning("Telegram token bulunamadı; uzaktan kontrol başlatılmadı.")
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._poll_loop,
            name="TelegramRemoteController",
            daemon=True,
        )
        self._thread.start()
        logger.info("Telegram uzaktan kontrol dinleyicisi başlatıldı (%s).", config.TELEGRAM_BOT_USERNAME)

    def stop(self) -> None:
        self._stop_event.set()

    def _is_authorized_chat(self, chat: dict) -> bool:
        cid = str(chat.get("id", "")).strip()
        ctype = (chat.get("type") or "").lower()
        if ctype == "private":
            return True
        if self.chat_id and cid == self.chat_id:
            return True
        return False

    def _get_next_offset(self) -> int:
        last_raw = self.db.get_state("telegram_last_update_id", "0")
        try:
            last_id = int(last_raw)
            return last_id + 1 if last_id > 0 else 0
        except ValueError:
            return 0

    def _process_updates_batch(
        self,
        updates: list[dict],
        offset: int,
        allow_async_scan: bool = True,
    ) -> tuple[int, int]:
        """Gelen update listesini işler; (yeni_offset, islenen_komut_sayisi) döner."""
        processed = 0
        for upd in updates:
            upd_id = int(upd.get("update_id", 0))
            if upd_id >= offset:
                offset = upd_id + 1
                self.db.set_state("telegram_last_update_id", str(upd_id))

            msg = upd.get("message") or {}
            text = msg.get("text") or ""
            chat = msg.get("chat") or {}
            if not text or not chat:
                continue
            if not self._is_authorized_chat(chat):
                continue

            cmd, args = parse_telegram_command(text)
            if not cmd:
                continue

            logger.info("Telegram komutu alındı: %s %s (chat=%s)", cmd, args, chat.get("id"))
            reply = handle_command(
                cmd,
                args,
                self.db,
                self.scanner,
                allow_async_scan=allow_async_scan,
            )
            send_message(
                text=reply,
                chat_id=str(chat.get("id")),
                token=self.token,
                disable_web_page_preview=True,
            )
            processed += 1
        return offset, processed

    def poll_once(self, timeout: int = 0, allow_async_scan: bool = True) -> int:
        """Tek seferlik Telegram getUpdates kontrolü yapar ve işlenen komut sayısını döndürür."""
        if not self.token:
            return 0

        offset = self._get_next_offset()
        api_url = f"https://api.telegram.org/bot{self.token}/getUpdates"
        params: dict[str, Any] = {"timeout": int(timeout), "allowed_updates": ["message"]}
        if offset > 0:
            params["offset"] = offset

        try:
            resp = requests.get(api_url, params=params, timeout=max(10, int(timeout) + 10))
            if resp.status_code == 409:
                logger.warning(
                    "Telegram getUpdates HTTP 409 çakışması: Başka bir bot örneği aynı anda dinliyor."
                )
                return 0
            if resp.status_code != 200:
                logger.warning("Telegram getUpdates HTTP %s döndürdü.", resp.status_code)
                return 0

            payload = resp.json() if resp.content else {}
            if not payload.get("ok"):
                logger.warning("Telegram getUpdates başarısız yanıt verdi: %s", payload)
                return 0

            updates = payload.get("result") or []
            _, processed = self._process_updates_batch(
                updates,
                offset,
                allow_async_scan=allow_async_scan,
            )
            return processed
        except requests.RequestException as exc:
            logger.warning("Telegram tek seferlik polling ağ hatası: %s", exc)
            return 0
        except Exception as exc:
            logger.warning("Telegram tek seferlik polling beklenmeyen hata: %s", exc)
            return 0

    def _poll_loop(self) -> None:
        offset = self._get_next_offset()
        api_url = f"https://api.telegram.org/bot{self.token}/getUpdates"

        while not self._stop_event.is_set():
            try:
                params: dict[str, Any] = {"timeout": 20, "allowed_updates": ["message"]}
                if offset > 0:
                    params["offset"] = offset
                resp = requests.get(api_url, params=params, timeout=30)
                if resp.status_code == 409:
                    logger.warning("Telegram polling HTTP 409 çakışması; başka bir bot örneği dinliyor olabilir.")
                    self._stop_event.wait(5)
                    continue
                if resp.status_code != 200:
                    self._stop_event.wait(5)
                    continue
                payload = resp.json()
                if not payload.get("ok"):
                    self._stop_event.wait(5)
                    continue

                updates = payload.get("result") or []
                offset, _ = self._process_updates_batch(updates, offset, allow_async_scan=True)
            except requests.RequestException as exc:
                logger.debug("Telegram polling ağ hatası: %s", exc)
                self._stop_event.wait(5)
            except Exception as exc:
                logger.warning("Telegram polling beklenmeyen hata: %s", exc)
                self._stop_event.wait(5)
