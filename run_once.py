"""GitHub Actions veya tek seferlik cron çalıştırmaları için tarayıcı giriş noktası."""

from __future__ import annotations

import argparse
import logging
import os
import sys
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


def _write_summary(summary_path: str, result: dict, tg_configured: bool, processed_cmds: int) -> None:
    if not summary_path:
        return
    path = Path(summary_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok = bool(result.get("ok"))
    status_label = "✅ Tamamlandı" if ok else "❌ Hata"
    if ok and int(result.get("blocked_count") or 0) > 0:
        status_label = "⚠️ Kısmi (Erişim Kısıtı)"

    tg_status = "Aktif" if tg_configured else "Eksik (TELEGRAM_TOKEN / CHAT_ID tanımlı değil)"
    lines = [
        "## Akıllı Amazon Fırsat Tarayıcı Özeti",
        "",
        "| Metrik | Değer |",
        "| :--- | :--- |",
        f"| **Durum** | {status_label} |",
        f"| **Taranan Ürün** | {int(result.get('checked_products') or 0)} |",
        f"| **Taranan Kural** | {int(result.get('checked_rules') or 0)} |",
        f"| **Gönderilen Telegram Bildirimi** | {int(result.get('alerts_sent') or 0)} |",
        f"| **Elenen İlan** | {int(result.get('rejected_count') or 0)} |",
        f"| **Erişim Kısıtı (Atlanan)** | {int(result.get('blocked_count') or 0)} |",
        f"| **İşlenen Telegram Komutu** | {int(processed_cmds)} |",
        f"| **Telegram Yapılandırması** | {tg_status} |",
        "",
        f"**Özet:** {result.get('summary') or result.get('error') or '—'}",
        "",
    ]
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Akıllı Amazon Türkiye Fırsat Botu — Tek seferlik tarama çalıştırıcı"
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Opsiyonel SQLite veritabanı yolu (varsayılan: config.DB_PATH)",
    )
    parser.add_argument(
        "--skip-telegram-poll",
        action="store_true",
        help="Tarama öncesi bekleyen Telegram komutlarını kontrol etmeyi atlar",
    )
    parser.add_argument(
        "--summary-file",
        default=os.getenv("GITHUB_STEP_SUMMARY", ""),
        help="Markdown özetinin yazılacağı dosya yolu",
    )
    return parser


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

    processed_cmds = 0
    if not args.skip_telegram_poll:
        try:
            processed_cmds = tg_controller.poll_once(timeout=0, allow_async_scan=False)
            if processed_cmds:
                logger.info("Tarama öncesi %d Telegram komutu işlendi.", processed_cmds)
        except Exception as exc:
            logger.warning("Telegram komut kontrolü sırasında hata (atlandı): %s", exc)

    result = scanner.run_full_scan(trigger="github_actions")
    if result.get("ok"):
        print(f"[TAMAM] {result.get('summary', 'Tarama tamamlandı.')}")
    else:
        print(f"[HATA] {result.get('error', 'Tarama başarısız oldu.')}", file=sys.stderr)

    try:
        _write_summary(args.summary_file, result, tg_configured, processed_cmds)
    except Exception as exc:
        logger.warning("Özet dosyası yazılamadı (%s): %s", args.summary_file, exc)

    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
