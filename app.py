"""Türkiye Piyasa Kıyaslamalı Akıllı Amazon Fırsat Botu — FastAPI Backend."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import config
from database import Database
from engine.scanner import ScannerService
from engine.telegram_bot import TelegramRemoteController

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("akilli_takip.app")


# ----------------------------------------------------------------------
# Pydantic İstek Modelleri
# ----------------------------------------------------------------------
class BotSettingsPatch(BaseModel):
    scan_interval_seconds: int = Field(..., ge=config.MIN_SCAN_INTERVAL, le=config.MAX_SCAN_INTERVAL)


class ProductCreateRequest(BaseModel):
    url: str = Field(..., min_length=5)
    target_price: float = Field(default=0.0, ge=0.0)
    category_tag: str = Field(default="")
    name: str = Field(default="")


class ProductPatchRequest(BaseModel):
    target_price: float | None = Field(default=None, ge=0.0)
    name: str | None = Field(default=None)
    category_tag: str | None = Field(default=None)
    is_active: bool | None = Field(default=None)


class RuleCreateRequest(BaseModel):
    id: str | None = None
    name: str = Field(..., min_length=2)
    rule_type: str = Field(default="search")
    keyword: str = Field(..., min_length=1)
    amazon_category: str = Field(default="")
    min_price: float = Field(default=0.0, ge=0.0)
    max_price: float = Field(default=0.0, ge=0.0)
    min_discount_pct: float = Field(default=5.0, ge=0.0, le=95.0)
    min_discount_tl: float = Field(default=400.0, ge=0.0)
    is_phone_rule: bool = Field(default=False)
    must_include_words: list[str] = Field(default_factory=list)
    exclude_words: list[str] = Field(default_factory=list)
    required_category_hints: list[str] = Field(default_factory=list)
    forbidden_category_hints: list[str] = Field(default_factory=list)
    is_active: bool = Field(default=True)


class RuleUpdateRequest(BaseModel):
    name: str | None = None
    rule_type: str | None = None
    keyword: str | None = None
    amazon_category: str | None = None
    min_price: float | None = Field(default=None, ge=0.0)
    max_price: float | None = Field(default=None, ge=0.0)
    min_discount_pct: float | None = Field(default=None, ge=0.0, le=95.0)
    min_discount_tl: float | None = Field(default=None, ge=0.0)
    is_phone_rule: bool | None = None
    must_include_words: list[str] | None = None
    exclude_words: list[str] | None = None
    required_category_hints: list[str] | None = None
    forbidden_category_hints: list[str] | None = None
    is_active: bool | None = None


# ----------------------------------------------------------------------
# Uygulama Fabrikası
# ----------------------------------------------------------------------
def create_app(
    db_path: str | Path | None = None,
    enable_background_loops: bool | None = None,
) -> FastAPI:
    db = Database(db_path=db_path)
    scanner = ScannerService(db=db)
    tg_controller = TelegramRemoteController(db=db, scanner=scanner)

    if enable_background_loops is None:
        run_bg = os.getenv("ENABLE_BACKGROUND_LOOPS", "1") != "0"
    else:
        run_bg = bool(enable_background_loops)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if run_bg:
            scanner.start()
            tg_controller.start()
            logger.info("Arka plan tarayıcı ve Telegram uzaktan kontrol aktif.")
        else:
            logger.info("Arka plan döngüleri devre dışı (ENABLE_BACKGROUND_LOOPS=0).")
        try:
            yield
        finally:
            scanner.stop()
            tg_controller.stop()
            logger.info("Uygulama güvenli şekilde durduruldu.")

    app = FastAPI(
        title="Akıllı Amazon Türkiye Fırsat Botu",
        description="Türkiye Piyasa Kıyaslamalı (Akakçe) Akıllı Amazon Fırsat Takip Sistemi",
        version="2.0.0",
        lifespan=lifespan,
    )

    app.state.db = db
    app.state.scanner = scanner
    app.state.telegram_controller = tg_controller

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Statik dosyalar (/static)
    config.STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")

    # ------------------------------------------------------------------
    # Ana Sayfa (Frontend)
    # ------------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    def serve_index():
        index_file = config.STATIC_DIR / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file), media_type="text/html; charset=utf-8")
        return HTMLResponse(
            content=(
                "<!doctype html><html lang='tr'><head><meta charset='utf-8'>"
                "<title>Akıllı Amazon Takip</title></head>"
                "<body style='font-family:sans-serif;padding:2rem'>"
                "<h2>Akıllı Amazon Türkiye Fırsat Botu API Hazır</h2>"
                "<p><code>static/index.html</code> henüz yüklenmedi. API durumu için "
                "<a href='/api/status'>/api/status</a> adresini inceleyebilirsiniz.</p>"
                "</body></html>"
            ),
            status_code=200,
        )

    # ------------------------------------------------------------------
    # Bot Durumu ve Kontrol Uç Noktaları
    # ------------------------------------------------------------------
    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        state = db.get_all_state()
        counts = db.get_dashboard_counts()
        try:
            interval_val = int(state.get("scan_interval_seconds") or config.DEFAULT_SCAN_INTERVAL)
        except ValueError:
            interval_val = config.DEFAULT_SCAN_INTERVAL
        try:
            total_scans = int(state.get("total_scans") or 0)
        except ValueError:
            total_scans = 0

        return {
            "bot_running": True,
            "is_scanning": scanner.is_scanning or state.get("is_scanning") == "1",
            "is_muted": state.get("is_muted") == "1",
            "telegram_bot_username": config.TELEGRAM_BOT_USERNAME,
            "telegram_group_name": config.TELEGRAM_GROUP_NAME,
            "telegram_chat_id": config.CHAT_ID,
            "scan_interval_seconds": interval_val,
            "last_scan_started_at": state.get("last_scan_started_at") or None,
            "last_scan_finished_at": state.get("last_scan_finished_at") or None,
            "last_scan_status": state.get("last_scan_status") or "Bekliyor",
            "last_scan_summary": state.get("last_scan_summary") or "Henüz tarama yapılmadı",
            "total_scans": total_scans,
            "active_products_count": counts["active_products_count"],
            "active_rules_count": counts["active_rules_count"],
            "rejected_fake_count": counts["rejected_fake_count"],
            "rejected_total_count": counts["rejected_total_count"],
            "alerts_24h_count": counts["alerts_24h_count"],
            "alerts_total_count": counts["alerts_total_count"],
        }

    @app.post("/api/scan-now")
    def scan_now() -> dict[str, Any]:
        started = scanner.trigger_scan_async(trigger="web")
        return {
            "ok": True,
            "started": started,
            "message": "Anlık tarama başlatıldı." if started else "Tarama zaten devam ediyor.",
        }

    @app.post("/api/bot/mute")
    def mute_bot() -> dict[str, Any]:
        db.set_state("is_muted", "1")
        return {"ok": True, "is_muted": True}

    @app.post("/api/bot/resume")
    def resume_bot() -> dict[str, Any]:
        db.set_state("is_muted", "0")
        return {"ok": True, "is_muted": False}

    @app.patch("/api/bot/settings")
    def update_bot_settings(body: BotSettingsPatch) -> dict[str, Any]:
        val = int(body.scan_interval_seconds)
        db.set_state("scan_interval_seconds", str(val))
        return {"ok": True, "scan_interval_seconds": val}

    # ------------------------------------------------------------------
    # Ürün Yönetimi CRUD + Geçmiş
    # ------------------------------------------------------------------
    @app.get("/api/products")
    def list_products(
        source_type: str | None = Query(default=None),
        search: str | None = Query(default=None),
        only_deals: bool = Query(default=False),
    ) -> dict[str, Any]:
        products = db.list_products(
            source_type=source_type,
            search=search,
            only_deals=only_deals,
        )
        return {"products": products}

    @app.post("/api/products")
    def add_product(body: ProductCreateRequest) -> dict[str, Any]:
        try:
            product, warning = scanner.add_or_refresh_product_by_url(
                url=body.url,
                target_price=body.target_price,
                category_tag=body.category_tag,
                custom_name=body.name,
            )
            return {"ok": True, "product": product, "warning": warning}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Ürün ekleme hatası")
            raise HTTPException(status_code=500, detail=f"Ürün eklenirken hata oluştu: {exc}") from exc

    @app.patch("/api/products/{product_id}")
    def patch_product(product_id: int, body: ProductPatchRequest) -> dict[str, Any]:
        fields = body.model_dump(exclude_none=True)
        updated = db.update_product_fields(product_id, fields)
        if not updated:
            raise HTTPException(status_code=404, detail="Ürün bulunamadı.")
        # Hedef fiyat veya aktiflik değiştiğinde fırsat puanı ve kararı anında yeniden hesaplanır
        recalculated = scanner.recalculate_product_score(product_id) or updated
        return {"ok": True, "product": recalculated}

    @app.post("/api/products/{product_id}/refresh")
    def refresh_product(product_id: int) -> dict[str, Any]:
        product, warning = scanner.refresh_single_product(product_id)
        if not product:
            raise HTTPException(status_code=404, detail="Ürün bulunamadı.")
        return {"ok": True, "product": product, "warning": warning}

    @app.delete("/api/products/{product_id}")
    def delete_product(product_id: int) -> dict[str, Any]:
        ok = db.delete_product(product_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Ürün bulunamadı.")
        return {"ok": True}

    @app.get("/api/products/{product_id}/history")
    def get_product_history(product_id: int) -> dict[str, Any]:
        prod = db.get_product(product_id)
        if not prod:
            raise HTTPException(status_code=404, detail="Ürün bulunamadı.")
        history = db.get_price_history(product_id, limit=200)
        notifications = db.list_notifications(limit=50, asin=prod["asin"])
        return {
            "product": prod,
            "history": history,
            "notifications": notifications,
        }

    # ------------------------------------------------------------------
    # Keşif & Depo Kuralları CRUD
    # ------------------------------------------------------------------
    @app.get("/api/rules")
    def list_rules() -> dict[str, Any]:
        return {"rules": db.list_rules()}

    @app.post("/api/rules")
    def create_rule(body: RuleCreateRequest) -> dict[str, Any]:
        if body.rule_type not in ("search", "depo"):
            raise HTTPException(status_code=400, detail="Kural tipi 'search' veya 'depo' olmalıdır.")
        try:
            rule = db.create_rule(body.model_dump())
            return {"ok": True, "rule": rule}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Kural oluşturulamadı: {exc}") from exc

    @app.put("/api/rules/{rule_id}")
    def update_rule(rule_id: str, body: RuleUpdateRequest) -> dict[str, Any]:
        data = body.model_dump(exclude_none=True)
        if "rule_type" in data and data["rule_type"] not in ("search", "depo"):
            raise HTTPException(status_code=400, detail="Kural tipi 'search' veya 'depo' olmalıdır.")
        updated = db.update_rule(rule_id, data)
        if not updated:
            raise HTTPException(status_code=404, detail="Kural bulunamadı.")
        return {"ok": True, "rule": updated}

    @app.delete("/api/rules/{rule_id}")
    def delete_rule(rule_id: str) -> dict[str, Any]:
        ok = db.delete_rule(rule_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Kural bulunamadı.")
        return {"ok": True}

    # ------------------------------------------------------------------
    # Elenen Sahte İndirimler ve Bildirim Geçmişi
    # ------------------------------------------------------------------
    @app.get("/api/rejected")
    def get_rejected(
        limit: int = Query(default=100, ge=1, le=500),
        reason_code: str | None = Query(default=None),
    ) -> dict[str, Any]:
        rejected = db.list_rejected_deals(limit=limit, reason_code=reason_code)
        stats = db.get_rejected_stats()
        return {
            "rejected": rejected,
            "stats": {
                "total": stats["total"],
                "fake_count": stats["fake_count"],
                "by_reason": stats["by_reason"],
            },
        }

    @app.get("/api/notifications")
    def get_notifications(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
        return {"notifications": db.list_notifications(limit=limit)}

    return app


app = create_app()


if __name__ == "__main__":
    logger.info("Akıllı Amazon Fırsat Botu başlatılıyor: http://%s:%s", config.HOST, config.PORT)
    uvicorn.run(
        app,
        host=config.HOST,
        port=config.PORT,
        log_level="info",
    )
