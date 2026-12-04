"""SQLite veritabanı katmanı (WAL modu, thread-safe, otomatik seed)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Generator

import config

TR_TZ = timezone(timedelta(hours=3))


def now_tr() -> datetime:
    return datetime.now(TR_TZ)


def now_iso() -> str:
    return now_tr().replace(microsecond=0).isoformat()


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TR_TZ)
        return dt
    except Exception:
        return None


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


class Database:
    """Thread-safe SQLite yöneticisi."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else config.DB_PATH
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection, None, None]:
        with self._lock:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=30.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                conn.execute("PRAGMA busy_timeout=15000;")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asin TEXT UNIQUE NOT NULL,
                    url TEXT NOT NULL,
                    name TEXT NOT NULL,
                    image_url TEXT DEFAULT '',
                    category_tag TEXT DEFAULT '',
                    source_type TEXT DEFAULT 'manual',
                    rule_id TEXT DEFAULT NULL,
                    target_price REAL DEFAULT 0.0,
                    current_amazon_price REAL DEFAULT NULL,
                    amazon_orig_price REAL DEFAULT NULL,
                    current_seller TEXT DEFAULT '',
                    in_stock INTEGER DEFAULT 1,
                    condition_label TEXT DEFAULT 'Yeni',
                    akakce_url TEXT DEFAULT '',
                    akakce_title TEXT DEFAULT '',
                    akakce_min_price REAL DEFAULT NULL,
                    akakce_min_store TEXT DEFAULT '',
                    akakce_competitor_min_price REAL DEFAULT NULL,
                    akakce_competitor_min_store TEXT DEFAULT '',
                    akakce_market_median REAL DEFAULT NULL,
                    akakce_offers_json TEXT DEFAULT '[]',
                    lowest_seen_price REAL DEFAULT NULL,
                    lowest_seen_at TEXT DEFAULT NULL,
                    deal_score INTEGER DEFAULT 0,
                    deal_verdict TEXT DEFAULT 'Bekliyor',
                    deal_reason TEXT DEFAULT '',
                    is_active INTEGER DEFAULT 1,
                    last_checked_at TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_products_source ON products(source_type, is_active);
                CREATE INDEX IF NOT EXISTS idx_products_asin ON products(asin);

                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_id INTEGER NOT NULL,
                    asin TEXT NOT NULL,
                    amazon_price REAL,
                    amazon_orig_price REAL,
                    akakce_min_price REAL,
                    akakce_competitor_min_price REAL,
                    akakce_min_store TEXT DEFAULT '',
                    seller TEXT DEFAULT '',
                    in_stock INTEGER DEFAULT 1,
                    deal_score INTEGER DEFAULT 0,
                    recorded_at TEXT NOT NULL,
                    FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_history_product ON price_history(product_id, recorded_at DESC);
                CREATE INDEX IF NOT EXISTS idx_history_asin ON price_history(asin, recorded_at DESC);

                CREATE TABLE IF NOT EXISTS rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    rule_type TEXT NOT NULL DEFAULT 'search',
                    keyword TEXT NOT NULL,
                    amazon_category TEXT DEFAULT '',
                    min_price REAL DEFAULT 0.0,
                    max_price REAL DEFAULT 0.0,
                    min_discount_pct REAL DEFAULT 5.0,
                    min_discount_tl REAL DEFAULT 400.0,
                    is_phone_rule INTEGER DEFAULT 0,
                    must_include_words_json TEXT DEFAULT '[]',
                    exclude_words_json TEXT DEFAULT '[]',
                    required_category_hints_json TEXT DEFAULT '[]',
                    forbidden_category_hints_json TEXT DEFAULT '[]',
                    is_active INTEGER DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_id INTEGER,
                    asin TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    amazon_price REAL NOT NULL,
                    market_ref_price REAL,
                    market_store TEXT DEFAULT '',
                    savings_tl REAL DEFAULT 0.0,
                    savings_pct REAL DEFAULT 0.0,
                    deal_score INTEGER DEFAULT 0,
                    message_text TEXT DEFAULT '',
                    sent_to_telegram INTEGER DEFAULT 0,
                    telegram_error TEXT DEFAULT '',
                    sent_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_notifications_asin ON notifications(asin, sent_at DESC);
                CREATE INDEX IF NOT EXISTS idx_notifications_sent ON notifications(sent_at DESC);

                CREATE TABLE IF NOT EXISTS rejected_deals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asin TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    url TEXT DEFAULT '',
                    rule_id TEXT DEFAULT NULL,
                    rule_name TEXT DEFAULT '',
                    amazon_price REAL,
                    market_ref_price REAL,
                    market_store TEXT DEFAULT '',
                    reason_code TEXT NOT NULL,
                    reason_detail TEXT NOT NULL,
                    rejected_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_rejected_time ON rejected_deals(rejected_at DESC);
                CREATE INDEX IF NOT EXISTS idx_rejected_reason ON rejected_deals(reason_code);
                CREATE INDEX IF NOT EXISTS idx_rejected_asin_reason ON rejected_deals(asin, reason_code, rejected_at DESC);

                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at TEXT NOT NULL
                );
                """
            )

            ts = now_iso()

            # Varsayılan bot_state anahtarları (yoksa ekle)
            default_state = {
                "is_muted": "0",
                "is_scanning": "0",
                "scan_interval_seconds": str(config.DEFAULT_SCAN_INTERVAL),
                "last_scan_started_at": "",
                "last_scan_finished_at": "",
                "last_scan_status": "Bekliyor",
                "last_scan_summary": "Henüz tarama yapılmadı",
                "total_scans": "0",
                "telegram_last_update_id": "0",
            }
            for k, v in default_state.items():
                conn.execute(
                    "INSERT OR IGNORE INTO bot_state (key, value, updated_at) VALUES (?, ?, ?)",
                    (k, v, ts),
                )

            # Açılışta kalan eski is_scanning bayrağını güvenli sıfırla
            conn.execute(
                "UPDATE bot_state SET value = '0', updated_at = ? WHERE key = 'is_scanning'",
                (ts,),
            )

            # Ürün tablosu boşsa başlangıç ürünlerini yükle
            prod_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
            if prod_count == 0:
                for p in config.SEED_PRODUCTS:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO products (
                            asin, url, name, category_tag, source_type, target_price,
                            in_stock, condition_label, deal_score, deal_verdict, deal_reason,
                            is_active, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 1, 'Yeni', 0, 'Taranmayı Bekliyor', '', 1, ?, ?)
                        """,
                        (
                            p["asin"].upper(),
                            p["url"],
                            p["name"],
                            p.get("category_tag", ""),
                            p.get("source_type", "manual"),
                            float(p.get("target_price", 0.0)),
                            ts,
                            ts,
                        ),
                    )

            # Kural tablosu boşsa başlangıç kurallarını yükle
            rule_count = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
            if rule_count == 0:
                for r in config.SEED_RULES:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO rules (
                            id, name, rule_type, keyword, amazon_category,
                            min_price, max_price, min_discount_pct, min_discount_tl,
                            is_phone_rule, must_include_words_json, exclude_words_json,
                            required_category_hints_json, forbidden_category_hints_json,
                            is_active, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            r["id"],
                            r["name"],
                            r.get("rule_type", "search"),
                            r["keyword"],
                            r.get("amazon_category", ""),
                            float(r.get("min_price", 0.0)),
                            float(r.get("max_price", 0.0)),
                            float(r.get("min_discount_pct", 5.0)),
                            float(r.get("min_discount_tl", 400.0)),
                            1 if r.get("is_phone_rule") else 0,
                            _json_dumps(r.get("must_include_words", [])),
                            _json_dumps(r.get("exclude_words", [])),
                            _json_dumps(r.get("required_category_hints", [])),
                            _json_dumps(r.get("forbidden_category_hints", [])),
                            1 if r.get("is_active", True) else 0,
                            ts,
                            ts,
                        ),
                    )

    # ------------------------------------------------------------------
    # Satır Dönüştürücüler
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_product(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        offers = _safe_json_loads(d.pop("akakce_offers_json", "[]"), [])
        d["akakce_offers"] = offers if isinstance(offers, list) else []
        d["in_stock"] = bool(d.get("in_stock", 1))
        d["is_active"] = bool(d.get("is_active", 1))
        return {
            "id": d["id"],
            "asin": d["asin"],
            "url": d["url"],
            "name": d["name"],
            "image_url": d.get("image_url") or "",
            "category_tag": d.get("category_tag") or "",
            "source_type": d.get("source_type") or "manual",
            "rule_id": d.get("rule_id"),
            "target_price": float(d.get("target_price") or 0.0),
            "current_amazon_price": d.get("current_amazon_price"),
            "amazon_orig_price": d.get("amazon_orig_price"),
            "current_seller": d.get("current_seller") or "",
            "in_stock": d["in_stock"],
            "condition_label": d.get("condition_label") or "Yeni",
            "akakce_url": d.get("akakce_url") or "",
            "akakce_title": d.get("akakce_title") or "",
            "akakce_min_price": d.get("akakce_min_price"),
            "akakce_min_store": d.get("akakce_min_store") or "",
            "akakce_competitor_min_price": d.get("akakce_competitor_min_price"),
            "akakce_competitor_min_store": d.get("akakce_competitor_min_store") or "",
            "akakce_market_median": d.get("akakce_market_median"),
            "akakce_offers": d["akakce_offers"],
            "lowest_seen_price": d.get("lowest_seen_price"),
            "lowest_seen_at": d.get("lowest_seen_at"),
            "deal_score": int(d.get("deal_score") or 0),
            "deal_verdict": d.get("deal_verdict") or "Bekliyor",
            "deal_reason": d.get("deal_reason") or "",
            "is_active": d["is_active"],
            "last_checked_at": d.get("last_checked_at"),
            "created_at": d.get("created_at"),
        }

    @staticmethod
    def _row_to_rule(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        return {
            "id": d["id"],
            "name": d["name"],
            "rule_type": d["rule_type"],
            "keyword": d["keyword"],
            "amazon_category": d.get("amazon_category") or "",
            "min_price": float(d.get("min_price") or 0.0),
            "max_price": float(d.get("max_price") or 0.0),
            "min_discount_pct": float(d.get("min_discount_pct") or 5.0),
            "min_discount_tl": float(d.get("min_discount_tl") or 400.0),
            "is_phone_rule": bool(d.get("is_phone_rule", 0)),
            "must_include_words": _safe_json_loads(d.get("must_include_words_json"), []),
            "exclude_words": _safe_json_loads(d.get("exclude_words_json"), []),
            "required_category_hints": _safe_json_loads(d.get("required_category_hints_json"), []),
            "forbidden_category_hints": _safe_json_loads(d.get("forbidden_category_hints_json"), []),
            "is_active": bool(d.get("is_active", 1)),
            "created_at": d.get("created_at"),
            "updated_at": d.get("updated_at"),
        }

    # ------------------------------------------------------------------
    # bot_state Yardımcıları
    # ------------------------------------------------------------------
    def get_state(self, key: str, default: str = "") -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
            return row["value"] if row and row["value"] is not None else default

    def set_state(self, key: str, value: Any) -> None:
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO bot_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(value), ts),
            )

    def get_all_state(self) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM bot_state").fetchall()
            return {r["key"]: (r["value"] or "") for r in rows}

    def increment_state_int(self, key: str, delta: int = 1) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
            cur = int(row["value"]) if row and row["value"] and str(row["value"]).lstrip("-").isdigit() else 0
            nxt = cur + delta
            ts = now_iso()
            conn.execute(
                """
                INSERT INTO bot_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(nxt), ts),
            )
            return nxt

    # ------------------------------------------------------------------
    # Ürün CRUD
    # ------------------------------------------------------------------
    def list_products(
        self,
        source_type: str | None = None,
        search: str | None = None,
        only_deals: bool = False,
        only_active: bool = False,
    ) -> list[dict]:
        query = "SELECT * FROM products WHERE 1=1"
        params: list[Any] = []
        if source_type and source_type != "all":
            query += " AND source_type = ?"
            params.append(source_type)
        if only_active:
            query += " AND is_active = 1"
        if only_deals:
            query += " AND deal_score >= 65 AND in_stock = 1"
        if search:
            like = f"%{search.strip()}%"
            query += " AND (name LIKE ? OR asin LIKE ? OR category_tag LIKE ? OR current_seller LIKE ?)"
            params.extend([like, like, like, like])
        query += " ORDER BY CASE WHEN source_type='manual' THEN 0 ELSE 1 END, deal_score DESC, id ASC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [self._row_to_product(r) for r in rows if r is not None]

    def get_product(self, product_id: int) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
            return self._row_to_product(row)

    def get_product_by_asin(self, asin: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM products WHERE asin = ?", (asin.upper(),)).fetchone()
            return self._row_to_product(row)

    def upsert_product(self, data: dict) -> dict:
        """ASIN bazlı ürün ekler veya günceller. lowest_seen_price sadece price > 0 ve in_stock ise güncellenir."""
        asin = data["asin"].upper().strip()
        ts = now_iso()

        with self.connect() as conn:
            existing = conn.execute("SELECT * FROM products WHERE asin = ?", (asin,)).fetchone()
            price = data.get("current_amazon_price")
            in_stock = bool(data.get("in_stock", True))

            if existing is None:
                lowest_price = None
                lowest_at = None
                if price is not None and float(price) > 0 and in_stock:
                    lowest_price = round(float(price), 2)
                    lowest_at = ts

                offers_json = _json_dumps(data.get("akakce_offers", []))
                cur = conn.execute(
                    """
                    INSERT INTO products (
                        asin, url, name, image_url, category_tag, source_type, rule_id,
                        target_price, current_amazon_price, amazon_orig_price,
                        current_seller, in_stock, condition_label,
                        akakce_url, akakce_title, akakce_min_price, akakce_min_store,
                        akakce_competitor_min_price, akakce_competitor_min_store,
                        akakce_market_median, akakce_offers_json,
                        lowest_seen_price, lowest_seen_at,
                        deal_score, deal_verdict, deal_reason,
                        is_active, last_checked_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        asin,
                        data.get("url") or f"https://www.amazon.com.tr/dp/{asin}",
                        data.get("name") or f"Amazon Ürün ({asin})",
                        data.get("image_url") or "",
                        data.get("category_tag") or "",
                        data.get("source_type") or "manual",
                        data.get("rule_id"),
                        float(data.get("target_price") or 0.0),
                        round(float(price), 2) if price is not None else None,
                        round(float(data["amazon_orig_price"]), 2)
                        if data.get("amazon_orig_price") is not None
                        else None,
                        data.get("current_seller") or "",
                        1 if in_stock else 0,
                        data.get("condition_label") or "Yeni",
                        data.get("akakce_url") or "",
                        data.get("akakce_title") or "",
                        round(float(data["akakce_min_price"]), 2)
                        if data.get("akakce_min_price") is not None
                        else None,
                        data.get("akakce_min_store") or "",
                        round(float(data["akakce_competitor_min_price"]), 2)
                        if data.get("akakce_competitor_min_price") is not None
                        else None,
                        data.get("akakce_competitor_min_store") or "",
                        round(float(data["akakce_market_median"]), 2)
                        if data.get("akakce_market_median") is not None
                        else None,
                        offers_json,
                        lowest_price,
                        lowest_at,
                        int(data.get("deal_score") or 0),
                        data.get("deal_verdict") or "Bekliyor",
                        data.get("deal_reason") or "",
                        1 if data.get("is_active", True) else 0,
                        data.get("last_checked_at"),
                        ts,
                        ts,
                    ),
                )
                row = conn.execute("SELECT * FROM products WHERE id = ?", (cur.lastrowid,)).fetchone()
                return self._row_to_product(row)  # type: ignore[return-value]

            # Mevcut ürünü güncelle (manuel kaynağı bozma!)
            ex = dict(existing)
            lowest_price = ex.get("lowest_seen_price")
            lowest_at = ex.get("lowest_seen_at")
            if price is not None and float(price) > 0 and in_stock:
                p_val = round(float(price), 2)
                if lowest_price is None or p_val < float(lowest_price):
                    lowest_price = p_val
                    lowest_at = ts

            source_type = ex["source_type"]
            if data.get("source_type") == "manual":
                source_type = "manual"
            elif not source_type:
                source_type = data.get("source_type") or "manual"

            target_price = ex["target_price"]
            if "target_price" in data and data["target_price"] is not None:
                # Eğer dışarıdan 0'dan büyük yeni hedef geldiyse veya açıkça zorlandıysa güncelle
                if float(data["target_price"]) > 0 or data.get("force_target_price"):
                    target_price = float(data["target_price"])

            offers_json = (
                _json_dumps(data["akakce_offers"])
                if "akakce_offers" in data and data["akakce_offers"] is not None
                else ex["akakce_offers_json"]
            )

            conn.execute(
                """
                UPDATE products SET
                    url = ?,
                    name = ?,
                    image_url = ?,
                    category_tag = ?,
                    source_type = ?,
                    rule_id = ?,
                    target_price = ?,
                    current_amazon_price = ?,
                    amazon_orig_price = ?,
                    current_seller = ?,
                    in_stock = ?,
                    condition_label = ?,
                    akakce_url = ?,
                    akakce_title = ?,
                    akakce_min_price = ?,
                    akakce_min_store = ?,
                    akakce_competitor_min_price = ?,
                    akakce_competitor_min_store = ?,
                    akakce_market_median = ?,
                    akakce_offers_json = ?,
                    lowest_seen_price = ?,
                    lowest_seen_at = ?,
                    deal_score = ?,
                    deal_verdict = ?,
                    deal_reason = ?,
                    is_active = ?,
                    last_checked_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    data.get("url") or ex["url"],
                    data.get("name") or ex["name"],
                    data.get("image_url") if data.get("image_url") else ex["image_url"],
                    data.get("category_tag") if data.get("category_tag") else ex["category_tag"],
                    source_type,
                    data.get("rule_id") if data.get("rule_id") is not None else ex["rule_id"],
                    float(target_price),
                    round(float(price), 2) if price is not None else ex["current_amazon_price"],
                    round(float(data["amazon_orig_price"]), 2)
                    if data.get("amazon_orig_price") is not None
                    else ex["amazon_orig_price"],
                    data.get("current_seller") if data.get("current_seller") is not None else ex["current_seller"],
                    1 if in_stock else 0,
                    data.get("condition_label") or ex["condition_label"],
                    data.get("akakce_url") if data.get("akakce_url") is not None else ex["akakce_url"],
                    data.get("akakce_title") if data.get("akakce_title") is not None else ex["akakce_title"],
                    round(float(data["akakce_min_price"]), 2)
                    if data.get("akakce_min_price") is not None
                    else ex["akakce_min_price"],
                    data.get("akakce_min_store")
                    if data.get("akakce_min_store") is not None
                    else ex["akakce_min_store"],
                    round(float(data["akakce_competitor_min_price"]), 2)
                    if data.get("akakce_competitor_min_price") is not None
                    else ex["akakce_competitor_min_price"],
                    data.get("akakce_competitor_min_store")
                    if data.get("akakce_competitor_min_store") is not None
                    else ex["akakce_competitor_min_store"],
                    round(float(data["akakce_market_median"]), 2)
                    if data.get("akakce_market_median") is not None
                    else ex["akakce_market_median"],
                    offers_json,
                    lowest_price,
                    lowest_at,
                    int(data["deal_score"]) if "deal_score" in data else ex["deal_score"],
                    data.get("deal_verdict") if "deal_verdict" in data else ex["deal_verdict"],
                    data.get("deal_reason") if "deal_reason" in data else ex["deal_reason"],
                    1 if data.get("is_active", bool(ex["is_active"])) else 0,
                    data.get("last_checked_at") or ex["last_checked_at"],
                    ts,
                    ex["id"],
                ),
            )
            row = conn.execute("SELECT * FROM products WHERE id = ?", (ex["id"],)).fetchone()
            return self._row_to_product(row)  # type: ignore[return-value]

    def update_product_fields(self, product_id: int, fields: dict) -> dict | None:
        allowed = {
            "target_price",
            "name",
            "category_tag",
            "is_active",
            "deal_score",
            "deal_verdict",
            "deal_reason",
        }
        updates: list[str] = []
        params: list[Any] = []
        for k, v in fields.items():
            if k not in allowed or v is None:
                continue
            if k == "is_active":
                updates.append("is_active = ?")
                params.append(1 if v else 0)
            elif k == "target_price":
                updates.append("target_price = ?")
                params.append(max(0.0, round(float(v), 2)))
            elif k == "deal_score":
                updates.append("deal_score = ?")
                params.append(int(v))
            else:
                updates.append(f"{k} = ?")
                params.append(str(v).strip())
        if not updates:
            return self.get_product(product_id)

        updates.append("updated_at = ?")
        params.append(now_iso())
        params.append(product_id)

        with self.connect() as conn:
            cur = conn.execute(
                f"UPDATE products SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
            return self._row_to_product(row)

    def delete_product(self, product_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Fiyat Geçmişi (price_history)
    # ------------------------------------------------------------------
    def add_price_history(
        self,
        product_id: int,
        asin: str,
        amazon_price: float | None,
        amazon_orig_price: float | None = None,
        akakce_min_price: float | None = None,
        akakce_competitor_min_price: float | None = None,
        akakce_min_store: str = "",
        seller: str = "",
        in_stock: bool = True,
        deal_score: int = 0,
    ) -> int:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO price_history (
                    product_id, asin, amazon_price, amazon_orig_price,
                    akakce_min_price, akakce_competitor_min_price, akakce_min_store,
                    seller, in_stock, deal_score, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    product_id,
                    asin.upper(),
                    round(float(amazon_price), 2) if amazon_price is not None else None,
                    round(float(amazon_orig_price), 2) if amazon_orig_price is not None else None,
                    round(float(akakce_min_price), 2) if akakce_min_price is not None else None,
                    round(float(akakce_competitor_min_price), 2)
                    if akakce_competitor_min_price is not None
                    else None,
                    akakce_min_store or "",
                    seller or "",
                    1 if in_stock else 0,
                    int(deal_score or 0),
                    ts,
                ),
            )
            return int(cur.lastrowid)

    def get_price_history(self, product_id: int, limit: int = 200) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM price_history
                WHERE product_id = ?
                ORDER BY recorded_at DESC, id DESC
                LIMIT ?
                """,
                (product_id, int(limit)),
            ).fetchall()
            result = []
            for r in reversed(rows):
                d = dict(r)
                d["in_stock"] = bool(d.get("in_stock", 1))
                result.append(d)
            return result

    # ------------------------------------------------------------------
    # Kurallar (rules)
    # ------------------------------------------------------------------
    def list_rules(self, only_active: bool = False) -> list[dict]:
        query = "SELECT * FROM rules"
        if only_active:
            query += " WHERE is_active = 1"
        query += " ORDER BY created_at ASC, id ASC"
        with self.connect() as conn:
            rows = conn.execute(query).fetchall()
            return [self._row_to_rule(r) for r in rows if r is not None]

    def get_rule(self, rule_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            return self._row_to_rule(row)

    def create_rule(self, data: dict) -> dict:
        ts = now_iso()
        rule_id = (data.get("id") or f"rule_{uuid.uuid4().hex[:8]}").strip()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO rules (
                    id, name, rule_type, keyword, amazon_category,
                    min_price, max_price, min_discount_pct, min_discount_tl,
                    is_phone_rule, must_include_words_json, exclude_words_json,
                    required_category_hints_json, forbidden_category_hints_json,
                    is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule_id,
                    data["name"].strip(),
                    data.get("rule_type", "search"),
                    data["keyword"].strip(),
                    (data.get("amazon_category") or "").strip(),
                    float(data.get("min_price") or 0.0),
                    float(data.get("max_price") or 0.0),
                    float(data.get("min_discount_pct") or 5.0),
                    float(data.get("min_discount_tl") or 400.0),
                    1 if data.get("is_phone_rule") else 0,
                    _json_dumps(data.get("must_include_words") or []),
                    _json_dumps(data.get("exclude_words") or []),
                    _json_dumps(data.get("required_category_hints") or []),
                    _json_dumps(data.get("forbidden_category_hints") or []),
                    1 if data.get("is_active", True) else 0,
                    ts,
                    ts,
                ),
            )
            row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            return self._row_to_rule(row)  # type: ignore[return-value]

    def update_rule(self, rule_id: str, data: dict) -> dict | None:
        existing = self.get_rule(rule_id)
        if existing is None:
            return None
        ts = now_iso()
        merged = {**existing, **{k: v for k, v in data.items() if v is not None}}
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE rules SET
                    name = ?,
                    rule_type = ?,
                    keyword = ?,
                    amazon_category = ?,
                    min_price = ?,
                    max_price = ?,
                    min_discount_pct = ?,
                    min_discount_tl = ?,
                    is_phone_rule = ?,
                    must_include_words_json = ?,
                    exclude_words_json = ?,
                    required_category_hints_json = ?,
                    forbidden_category_hints_json = ?,
                    is_active = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    str(merged["name"]).strip(),
                    str(merged.get("rule_type") or "search"),
                    str(merged["keyword"]).strip(),
                    str(merged.get("amazon_category") or "").strip(),
                    float(merged.get("min_price") or 0.0),
                    float(merged.get("max_price") or 0.0),
                    float(merged.get("min_discount_pct") or 5.0),
                    float(merged.get("min_discount_tl") or 400.0),
                    1 if merged.get("is_phone_rule") else 0,
                    _json_dumps(merged.get("must_include_words") or []),
                    _json_dumps(merged.get("exclude_words") or []),
                    _json_dumps(merged.get("required_category_hints") or []),
                    _json_dumps(merged.get("forbidden_category_hints") or []),
                    1 if merged.get("is_active", True) else 0,
                    ts,
                    rule_id,
                ),
            )
            row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            return self._row_to_rule(row)

    def delete_rule(self, rule_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Bildirimler (notifications) ve 24 Saat Soğuma
    # ------------------------------------------------------------------
    def add_notification(
        self,
        asin: str,
        product_name: str,
        alert_type: str,
        amazon_price: float,
        product_id: int | None = None,
        market_ref_price: float | None = None,
        market_store: str = "",
        savings_tl: float = 0.0,
        savings_pct: float = 0.0,
        deal_score: int = 0,
        message_text: str = "",
        sent_to_telegram: bool = False,
        telegram_error: str = "",
    ) -> dict:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO notifications (
                    product_id, asin, product_name, alert_type, amazon_price,
                    market_ref_price, market_store, savings_tl, savings_pct,
                    deal_score, message_text, sent_to_telegram, telegram_error, sent_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    product_id,
                    asin.upper(),
                    product_name,
                    alert_type,
                    round(float(amazon_price), 2),
                    round(float(market_ref_price), 2) if market_ref_price is not None else None,
                    market_store or "",
                    round(float(savings_tl), 2),
                    round(float(savings_pct), 2),
                    int(deal_score or 0),
                    message_text,
                    1 if sent_to_telegram else 0,
                    telegram_error or "",
                    ts,
                ),
            )
            row = conn.execute("SELECT * FROM notifications WHERE id = ?", (cur.lastrowid,)).fetchone()
            d = dict(row)
            d["sent_to_telegram"] = bool(d["sent_to_telegram"])
            return d

    def get_recent_notification(self, asin: str, hours: float = 24.0) -> dict | None:
        cutoff = (now_tr() - timedelta(hours=hours)).replace(microsecond=0).isoformat()
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM notifications
                WHERE asin = ? AND sent_to_telegram = 1 AND sent_at >= ?
                ORDER BY sent_at DESC, id DESC
                LIMIT 1
                """,
                (asin.upper(), cutoff),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["sent_to_telegram"] = bool(d["sent_to_telegram"])
            dt = parse_iso(d["sent_at"])
            if dt:
                d["hours_ago"] = max(0.0, (now_tr() - dt).total_seconds() / 3600.0)
            else:
                d["hours_ago"] = 0.0
            return d

    def list_notifications(self, limit: int = 50, asin: str | None = None) -> list[dict]:
        query = "SELECT * FROM notifications"
        params: list[Any] = []
        if asin:
            query += " WHERE asin = ?"
            params.append(asin.upper())
        query += " ORDER BY sent_at DESC, id DESC LIMIT ?"
        params.append(int(limit))
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["sent_to_telegram"] = bool(d["sent_to_telegram"])
                out.append(d)
            return out

    def count_notifications(self, hours: float | None = None) -> int:
        with self.connect() as conn:
            if hours is not None:
                cutoff = (now_tr() - timedelta(hours=hours)).replace(microsecond=0).isoformat()
                return int(
                    conn.execute(
                        "SELECT COUNT(*) FROM notifications WHERE sent_to_telegram = 1 AND sent_at >= ?",
                        (cutoff,),
                    ).fetchone()[0]
                )
            return int(
                conn.execute("SELECT COUNT(*) FROM notifications WHERE sent_to_telegram = 1").fetchone()[0]
            )

    # ------------------------------------------------------------------
    # Elenen Sahte İndirimler / Aksesuarlar (rejected_deals)
    # ------------------------------------------------------------------
    def add_rejected_deal(
        self,
        asin: str,
        product_name: str,
        reason_code: str,
        reason_detail: str,
        url: str = "",
        rule_id: str | None = None,
        rule_name: str = "",
        amazon_price: float | None = None,
        market_ref_price: float | None = None,
        market_store: str = "",
    ) -> int:
        """Aynı ASIN + aynı reason_code için son 1 saatte mükerrer şişirmeyi önleyerek kaydeder."""
        ts = now_iso()
        cutoff = (now_tr() - timedelta(hours=1)).replace(microsecond=0).isoformat()
        asin_u = (asin or "UNKNOWN").upper()

        with self.connect() as conn:
            recent = conn.execute(
                """
                SELECT id FROM rejected_deals
                WHERE asin = ? AND reason_code = ? AND rejected_at >= ?
                ORDER BY id DESC LIMIT 1
                """,
                (asin_u, reason_code, cutoff),
            ).fetchone()

            if recent:
                conn.execute(
                    """
                    UPDATE rejected_deals SET
                        product_name = ?,
                        url = ?,
                        rule_id = ?,
                        rule_name = ?,
                        amazon_price = ?,
                        market_ref_price = ?,
                        market_store = ?,
                        reason_detail = ?,
                        rejected_at = ?
                    WHERE id = ?
                    """,
                    (
                        product_name,
                        url or "",
                        rule_id,
                        rule_name or "",
                        round(float(amazon_price), 2) if amazon_price is not None else None,
                        round(float(market_ref_price), 2) if market_ref_price is not None else None,
                        market_store or "",
                        reason_detail,
                        ts,
                        recent["id"],
                    ),
                )
                return int(recent["id"])

            cur = conn.execute(
                """
                INSERT INTO rejected_deals (
                    asin, product_name, url, rule_id, rule_name,
                    amazon_price, market_ref_price, market_store,
                    reason_code, reason_detail, rejected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asin_u,
                    product_name,
                    url or "",
                    rule_id,
                    rule_name or "",
                    round(float(amazon_price), 2) if amazon_price is not None else None,
                    round(float(market_ref_price), 2) if market_ref_price is not None else None,
                    market_store or "",
                    reason_code,
                    reason_detail,
                    ts,
                ),
            )
            return int(cur.lastrowid)

    def list_rejected_deals(self, limit: int = 100, reason_code: str | None = None) -> list[dict]:
        query = "SELECT * FROM rejected_deals"
        params: list[Any] = []
        if reason_code and reason_code != "all":
            query += " WHERE reason_code = ?"
            params.append(reason_code)
        query += " ORDER BY rejected_at DESC, id DESC LIMIT ?"
        params.append(int(limit))
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def get_rejected_stats(self) -> dict:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT reason_code, COUNT(*) AS cnt FROM rejected_deals GROUP BY reason_code"
            ).fetchall()
            by_reason = {r["reason_code"]: int(r["cnt"]) for r in rows}
            total = sum(by_reason.values())
            fake_count = sum(by_reason.get(c, 0) for c in config.FAKE_REJECTION_CODES)
            return {
                "total": total,
                "fake_count": fake_count,
                "by_reason": by_reason,
            }

    # ------------------------------------------------------------------
    # Dashboard Özet Sayıları
    # ------------------------------------------------------------------
    def get_dashboard_counts(self) -> dict:
        with self.connect() as conn:
            active_products = int(
                conn.execute("SELECT COUNT(*) FROM products WHERE is_active = 1").fetchone()[0]
            )
            active_rules = int(
                conn.execute("SELECT COUNT(*) FROM rules WHERE is_active = 1").fetchone()[0]
            )
        rej = self.get_rejected_stats()
        return {
            "active_products_count": active_products,
            "active_rules_count": active_rules,
            "rejected_fake_count": rej["fake_count"],
            "rejected_total_count": rej["total"],
            "alerts_24h_count": self.count_notifications(hours=24.0),
            "alerts_total_count": self.count_notifications(),
        }
