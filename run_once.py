"""GitHub Actions veya tek seferlik/vardiyalı cron çalıştırmaları için tarayıcı giriş noktası."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from typing import Sequence

import config
from database import Database
from engine.scanner import ScannerService
from engine.telegram_bot import TelegramRemoteController


def _configure_utf8_streams() -> None:
    """Windows ve CI ortamlarında UTF-8 çıktı/log uyumluluğunu garanti eder."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _write_summary(
    summary_path: str,
    totals: dict,
    tg_configured: bool,
    processed_cmds: int,
) -> None:
    if not summary_path:
        return
    path = Path(summary_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok = bool(totals.get("ok"))
    status_label = "✅ Tamamlandı" if ok else "❌ Hata"
    if ok and int(totals.get("blocked_count") or 0) > 0:
        status_label = "⚠️ Kısmi (Erişim Kısıtı)"

    tg_status = "Aktif" if tg_configured else "Eksik (TELEGRAM_TOKEN / CHAT_ID tanımlı değil)"
    lines = [
        "## Akıllı Amazon Fırsat Tarayıcı Özeti",
        "",
        "| Metrik | Değer |",
        "| :--- | :--- |",
        f"| **Durum** | {status_label} |",
        f"| **Tamamlanan Tur** | {int(totals.get('rounds_completed') or 0)} |",
        f"| **Taranan Ürün (Toplam)** | {int(totals.get('checked_products') or 0)} |",
        f"| **Taranan Kural (Toplam)** | {int(totals.get('checked_rules') or 0)} |",
        f"| **Gönderilen Telegram Bildirimi** | {int(totals.get('alerts_sent') or 0)} |",
        f"| **Elenen İlan (Toplam)** | {int(totals.get('rejected_count') or 0)} |",
        f"| **Erişim Kısıtı (Atlanan)** | {int(totals.get('blocked_count') or 0)} |",
        f"| **İşlenen Telegram Komutu** | {int(processed_cmds)} |",
        f"| **Telegram Yapılandırması** | {tg_status} |",
        "",
        f"**Son Tur Özeti:** {totals.get('last_summary') or totals.get('last_error') or '—'}",
        "",
    ]
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Akıllı Amazon Türkiye Fırsat Botu — Tek seferlik veya vardiyalı tarama çalıştırıcı"
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Opsiyonel SQLite veritabanı yolu (varsayılan: config.DB_PATH)",
    )
    parser.add_argument(
        "--skip-telegram-poll",
        action="store_true",
        help="Tarama öncesi ve aralarda bekleyen Telegram komutlarını kontrol etmeyi atlar",
    )
    parser.add_argument(
        "--summary-file",
        default=os.getenv("GITHUB_STEP_SUMMARY", ""),
        help="Markdown özetinin yazılacağı dosya yolu",
    )
    parser.add_argument(
        "--duration-minutes",
        type=float,
        default=0.0,
        help="0 ise tek tarama yapar; > 0 ise belirtilen dakika boyunca aralıklı tarama döndürür",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=600,
        help="Vardiyalı modda turlar arası hedef bekleme süresi (saniye, varsayılan: 600)",
    )
    return parser


def _poll_telegram_safe(
    tg_controller: TelegramRemoteController,
    logger: logging.Logger,
) -> int:
    try:
        cnt = tg_controller.poll_once(timeout=0, allow_async_scan=False)
        if cnt:
            logger.info("%d Telegram komutu işlendi.", cnt)
        return cnt
    except Exception as exc:
        logger.warning("Telegram komut kontrolü sırasında hata (atlandı): %s", exc)
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    _configure_utf8_streams()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logger = logging.getLogger("akilli_takip.run_once")

    args = build_parser().parse_args(list(argv) if argv is not None else None)

    db = Database(db_path=args.db_path)
    scanner = ScannerService(db=db)
    tg_controller = TelegramRemoteController(db=db, scanner=scanner)

    tg_configured = bool(config.TELEGRAM_TOKEN and config.CHAT_ID)
    if not tg_configured:
        logger.warning(
            "TELEGRAM_TOKEN veya CHAT_ID ortam değişkeni tanımlı değil; Telegram bildirimleri gönderilemeyecek."
        )

    duration_sec = max(0.0, float(args.duration_minutes) * 60.0)
    interval_sec = max(1, int(args.interval_seconds))
    deadline = (time.monotonic() + duration_sec) if duration_sec > 0 else None
    min_round_buffer = 180.0 if args.duration_minutes >= 10 else 0.0

    totals = {
        "ok": False,
        "rounds_completed": 0,
        "checked_products": 0,
        "checked_rules": 0,
        "alerts_sent": 0,
        "rejected_count": 0,
        "blocked_count": 0,
        "last_summary": "",
        "last_error": "",
    }
    processed_cmds = 0
    round_num = 0

    while True:
        round_num += 1
        round_start = time.monotonic()

        if not args.skip_telegram_poll:
            processed_cmds += _poll_telegram_safe(tg_controller, logger)

        res = scanner.run_full_scan(trigger="github_actions")
        totals["rounds_completed"] = round_num
        if res.get("ok"):
            totals["ok"] = True
            totals["checked_products"] += int(res.get("checked_products") or 0)
            totals["checked_rules"] += int(res.get("checked_rules") or 0)
            totals["alerts_sent"] += int(res.get("alerts_sent") or 0)
            totals["rejected_count"] += int(res.get("rejected_count") or 0)
            totals["blocked_count"] += int(res.get("blocked_count") or 0)
            totals["last_summary"] = str(res.get("summary") or "Tarama tamamlandı.")
            logger.info("[TUR #%d] %s", round_num, totals["last_summary"])
        else:
            totals["last_error"] = str(res.get("error") or "Tarama başarısız oldu.")
            logger.error("[TUR #%d] Hata: %s", round_num, totals["last_error"])

        if deadline is None:
            break

        elapsed = time.monotonic() - round_start
        wait_sec = max(0.0, interval_sec - elapsed)
        remaining = deadline - time.monotonic()
        if remaining <= wait_sec + min_round_buffer:
            logger.info(
                "Vardiya süresi tamamlanıyor (kalan=%.0f sn); sonlandırma ve önbellek kaydına geçiliyor.",
                max(0.0, remaining),
            )
            break

        # Bekleme sırasında her ~60 saniyede bir Telegram komutlarını kontrol et
        slept = 0.0
        while slept < wait_sec:
            chunk = min(60.0, wait_sec - slept)
            time.sleep(chunk)
            slept += chunk
            if slept < wait_sec and not args.skip_telegram_poll:
                processed_cmds += _poll_telegram_safe(tg_controller, logger)

    final_summary = (
        f"{totals['rounds_completed']} tur | "
        f"{totals['checked_products']} ürün, {totals['checked_rules']} kural tarandı | "
        f"{totals['alerts_sent']} bildirim, {totals['rejected_count']} elendi"
    )
    if totals["blocked_count"] > 0:
        final_summary += f" | {totals['blocked_count']} erişim kısıtı atlandı"

    if totals["ok"]:
        print(f"[TAMAM] {final_summary}")
    else:
        print(f"[HATA] {totals['last_error'] or 'Tarama başarısız oldu.'}", file=sys.stderr)

    try:
        _write_summary(args.summary_file, totals, tg_configured, processed_cmds)
    except Exception as exc:
        logger.warning("Özet dosyası yazılamadı (%s): %s", args.summary_file, exc)

    return 0 if totals["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
