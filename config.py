"""Türkiye Piyasa Kıyaslamalı Akıllı Amazon Fırsat Botu - Yapılandırma."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "akilli_takip.db")))

HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8765"))

DEFAULT_SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL_SECONDS", "300"))
MIN_SCAN_INTERVAL = 60
MAX_SCAN_INTERVAL = 86400

# Telegram Yapılandırması (yalnızca ortam değişkeni / .env / GitHub Secrets üzerinden okunur)
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "").strip()
TELEGRAM_BOT_USERNAME = "@AliAmazonTakip_bot"
TELEGRAM_GROUP_NAME = "Amazon İndirim Gravity"

# Test ortamında arka plan döngülerini devre dışı bırakabilmek için bayrak
ENABLE_BACKGROUND_LOOPS = os.getenv("ENABLE_BACKGROUND_LOOPS", "1") != "0"

# Akıllı Fırsat Hakemi Sabitleri
SMALL_FLUCTUATION_TL = 350.0
SMALL_FLUCTUATION_PCT = 3.0

PHONE_HIGH_BASE_PRICE = 50000.0
PHONE_HIGH_MIN_DISCOUNT_TL = 5000.0
PHONE_LOW_MIN_DISCOUNT_TL = 2000.0

COOLDOWN_HOURS = 24.0
COOLDOWN_RETRIGGER_MIN_TL = 500.0
COOLDOWN_RETRIGGER_MIN_PCT = 5.0

PRICE_ERROR_MIN_PCT = 25.0
PRICE_ERROR_MIN_TL = 1000.0
PRICE_ERROR_HIGH_BASE = 20000.0
PRICE_ERROR_HIGH_MIN_PCT = 20.0
PRICE_ERROR_HIGH_MIN_TL = 5000.0

DEFAULT_MIN_DISCOUNT_TL = 400.0
DEFAULT_MIN_DISCOUNT_PCT = 5.0

# Sahte indirim / gürültü elenme kodları (istatistik için)
FAKE_REJECTION_CODES = (
    "FAKE_DISCOUNT_ABOVE_MARKET",
    "SMALL_FLUCTUATION",
    "PHONE_THRESHOLD_NOT_MET",
    "THRESHOLD_NOT_MET",
)

# Başlangıç Ürünleri (Veritabanı boşsa otomatik yüklenir)
SEED_PRODUCTS: list[dict] = [
    {
        "name": "Logitech MX Master 4 Dokunsal Kablosuz Mouse",
        "url": "https://www.amazon.com.tr/dp/B0FHHV6CQK",
        "asin": "B0FHHV6CQK",
        "target_price": 4000.0,
        "category_tag": "Mouse",
        "source_type": "manual",
    },
    {
        "name": "Logitech MX Master 3S Bluetooth Edition",
        "url": "https://www.amazon.com.tr/dp/B0FHHSHJ5L",
        "asin": "B0FHHSHJ5L",
        "target_price": 3500.0,
        "category_tag": "Mouse",
        "source_type": "manual",
    },
    {
        "name": "Logitech MX Keys S Kablosuz Klavye",
        "url": "https://www.amazon.com.tr/dp/B07W6JN5BK",
        "asin": "B07W6JN5BK",
        "target_price": 4000.0,
        "category_tag": "Klavye",
        "source_type": "manual",
    },
]

# Başlangıç Arama & Amazon Depo Kuralları
SEED_RULES: list[dict] = [
    {
        "id": "rule_iphone",
        "name": "iPhone Cep Telefonları",
        "rule_type": "search",
        "keyword": "iphone",
        "amazon_category": "electronics",
        "min_price": 22000.0,
        "max_price": 200000.0,
        "min_discount_pct": 4.0,
        "min_discount_tl": 2000.0,
        "is_phone_rule": True,
        "must_include_words": ["iphone"],
        "exclude_words": [
            "kılıf",
            "kilif",
            "cam",
            "koruyucu",
            "kapak",
            "kordon",
            "adaptör",
            "kablo",
            "tutucu",
            "cüzdan",
            "çanta",
            "stand",
            "lens",
            "kulaklık",
            "airpods",
            "watch",
            "saat",
            "ipad",
            "tablet",
            "şarj",
            "powerbank",
            "oyun",
            "kol",
            "controller",
            "gamepad",
        ],
        "required_category_hints": ["cep telefon", "akıllı telefon", "iphone"],
        "forbidden_category_hints": [
            "kılıf",
            "aksesuar",
            "kulaklık",
            "saat",
            "tablet",
            "şarj",
            "kablo",
            "oyun",
        ],
        "is_active": True,
    },
    {
        "id": "rule_depo_phones",
        "name": "Amazon Depo Kutusu Açılmış Cep Telefonları",
        "rule_type": "depo",
        "keyword": "cep telefonu",
        "amazon_category": "warehouse-deals",
        "min_price": 8000.0,
        "max_price": 200000.0,
        "min_discount_pct": 5.0,
        "min_discount_tl": 2000.0,
        "is_phone_rule": True,
        "must_include_words": [],
        "exclude_words": [
            "kılıf",
            "cam",
            "koruyucu",
            "adaptör",
            "kablo",
            "kulaklık",
            "saat",
            "watch",
            "tablet",
            "ipad",
            "klavye",
            "mouse",
            "monitör",
            "oyun",
            "kol",
            "controller",
            "gamepad",
            "hoparlör",
        ],
        "required_category_hints": ["cep telefon", "akıllı telefon"],
        "forbidden_category_hints": [
            "kılıf",
            "aksesuar",
            "kulaklık",
            "saat",
            "tablet",
            "bilgisayar",
            "oyun",
        ],
        "is_active": True,
    },
    {
        "id": "rule_monitor_23",
        "name": "23 İnç+ Ofis Monitörleri (4.000 TL Altı)",
        "rule_type": "search",
        "keyword": "24 inç monitör",
        "amazon_category": "computers",
        "min_price": 1800.0,
        "max_price": 4000.0,
        "min_discount_pct": 7.0,
        "min_discount_tl": 400.0,
        "is_phone_rule": False,
        "must_include_words": ["monitör", "monitor"],
        "exclude_words": [
            "kolu",
            "kol",
            "stand",
            "standı",
            "askı",
            "kablo",
            "temizleme",
            "filtre",
            "çanta",
            "adaptör",
            "kılıf",
            "ışık",
            "çift",
            "21.5",
            '22"',
            "22''",
            "22 inç",
            '21"',
            "21 inç",
            '19"',
            '18"',
            "15.6",
            "14 inç",
            "16 inç",
            "taşınabilir",
        ],
        "required_category_hints": ["monitör"],
        "forbidden_category_hints": ["askı", "stand", "kablo", "aksesuar"],
        "is_active": True,
    },
    {
        "id": "rule_ps5",
        "name": "PlayStation 5 Oyun Konsolu (29.000 TL Altı)",
        "rule_type": "search",
        "keyword": "playstation 5 konsol",
        "amazon_category": "videogames",
        "min_price": 17000.0,
        "max_price": 29000.0,
        "min_discount_pct": 6.0,
        "min_discount_tl": 1000.0,
        "is_phone_rule": False,
        "must_include_words": [
            "konsol",
            "console",
            "slim",
            "digital",
            "dijital",
            "diskli",
            "disc",
            "chassis",
            "şasi",
        ],
        "exclude_words": [
            "kontrol cihazı",
            "kontrolcüsü",
            "controller",
            "dualsense",
            "gamepad",
            "joystick",
            "şarj istasyonu",
            "şarj standı",
            "stant",
            "kulaklık",
            "headset",
            "pulse 3d",
            "pulse elite",
            "kapak",
            "cover",
            "faceplate",
            "kılıf",
            "çanta",
            "taşıma çantası",
            "kablo",
            "hdmi",
            "adaptör",
            "direksiyon",
            "pedal",
            "sticker",
            "skin",
            "koruyucu",
            "soğutucu fan",
            "kamera",
            "kumanda",
            "vr2",
            "portal",
            "sadece oyun",
            "standart sürüm oyun",
            "standard edition game",
            "ps5 oyun",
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
        ],
        "required_category_hints": ["konsol", "playstation 5"],
        "forbidden_category_hints": [
            "oyunlar",
            "aksesuarlar",
            "kontrol cihazları",
            "kulaklıklar",
        ],
        "is_active": True,
    },
]
