"""Ortak Türkçe metin normalizasyon ve fiyat ayrıştırma yardımcıları."""

from __future__ import annotations

import re

_FOLD_MAP = str.maketrans(
    {
        "ç": "c",
        "Ç": "c",
        "ğ": "g",
        "Ğ": "g",
        "ı": "i",
        "I": "i",
        "İ": "i",
        "ö": "o",
        "Ö": "o",
        "ş": "s",
        "Ş": "s",
        "ü": "u",
        "Ü": "u",
    }
)


def tr_lower(text: str | None) -> str:
    """Türkçe büyük/küçük harf dönüşümünü combining dot olmadan güvenli yapar."""
    if not text:
        return ""
    return (
        text.replace("İ", "i")
        .replace("I", "ı")
        .replace("\u0307", "")
        .lower()
    )


def fold_tr(text: str | None) -> str:
    """Türkçe karakterleri ASCII karşılığına katlayıp küçük harfe çevirir."""
    if not text:
        return ""
    cleaned = text.replace("\u0307", "").translate(_FOLD_MAP).lower()
    return re.sub(r"\s+", " ", cleaned).strip()


def word_match(text: str, keyword: str) -> bool:
    """Türkçe ek uyumlu, kısa kelimelerde alt-dize çakışmasını önleyen akıllı kelime eşleştirici."""
    if not text or not keyword:
        return False
    ft = fold_tr(text)
    fk = fold_tr(keyword)
    if not fk:
        return False

    esc = re.escape(fk)
    starts_alnum = fk[0].isalnum()
    ends_alnum = fk[-1].isalnum()

    prefix = r"(?<![a-z0-9])" if starts_alnum else ""
    if fk == "stand":
        pattern = rf"{prefix}stand(?:i|lar|lari)?(?![a-z0-9])"
    elif ends_alnum and len(fk) <= 3 and " " not in fk:
        pattern = rf"{prefix}{esc}(?![a-z0-9])"
    else:
        pattern = rf"{prefix}{esc}"
    return bool(re.search(pattern, ft))


def parse_tr_price(raw: str | int | float | None) -> float | None:
    """Türkçe ve uluslararası para birimi metinlerini hatasız float değere çevirir."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return round(val, 2) if val > 0 else None

    text = str(raw).strip()
    if not text:
        return None

    # Sayı bloğunu yakala (örn: 119.999,50 veya 5.048,96 veya 4200.50 veya 27.500)
    m = re.search(r"(\d[\d\.\,\s]*\d|\d)", text)
    if not m:
        return None
    num = re.sub(r"\s+", "", m.group(1))

    if "," in num and "." in num:
        # Hangisi sondaysa o ondalık ayırıcıdır (TR: 5.048,96 | US: 5,048.96)
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif "," in num:
        parts = num.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            num = parts[0] + "." + parts[1]
        else:
            num = num.replace(",", "")
    elif "." in num:
        parts = num.split(".")
        # 24.500 veya 1.234.567 -> binlik ayırıcı; 4200.50 -> ondalık
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            num = parts[0] + "." + parts[1]
        else:
            num = num.replace(".", "")

    try:
        val = float(num)
    except ValueError:
        return None
    if val <= 0:
        return None
    return round(val, 2)
