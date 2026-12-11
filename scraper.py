import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# ==========================================
# 使用者可調整設定區
# ==========================================
CONFIG = {
    "stations": [
        {"id": "jiangzicui", "name": "江子翠站", "keywords": ["江子翠", "江翠北"]},
        {"id": "haishan", "name": "海山站", "keywords": ["海山站", "海山"]},
        {"id": "tucheng", "name": "土城站", "keywords": ["土城站", "土城捷運"]},
    ],
    "max_age_years": 15,          # 屋齡上限（設為 None 則不限）
    "keep_days": 14,              # 歷史紀錄保留天數
    "max_items_per_station": 20,  # 每次每個站點最多抓取筆數
}

TZ_TW = timezone(timedelta(hours=8))
TODAY_STR = datetime.now(TZ_TW).strftime("%Y-%m-%d")
NOW_ISO = datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M:%S")
DATA_PATH = Path("data/listings.json")


def load_existing_data() -> dict:
    if DATA_PATH.exists():
        try:
            with open(DATA_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"last_updated": "", "source_status": {}, "listings": []}


def parse_number(text: str):
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)", text.replace(",", ""))
    return float(m.group(1)) if m else None


def scrape_591(page, station: dict) -> tuple[list[dict], str]:
    """抓取 591 房屋交易網（新北市，依最新上架排序）"""
    results = []
    keyword = station["keywords"][0]
    # regionid=3 為新北市，order=posttime_desc 為最新上架排序
    url = f"https://sale.591.com.tw/?shType=list&regionid=3&keywords={quote(keyword)}&order=posttime_desc"

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4500)

        # 捲動頁面觸發動態載入
        page.mouse.wheel(0, 1200)
        page.wait_for_timeout(1500)

        html = page.content()
        soup = BeautifulSoup(html, "html.parser")

        # 591 列表卡片（若網站改版可調整此處 selector）
        cards = soup.select(".houseList-item, .property-list-item, [class*='houseList-item']")
        if not cards:
            return results, "empty_or_blocked"

        for card in cards[: CONFIG["max_items_per_station"]]:
            link_el = card.select_one("a[href*='home/house/detail'], a[href*='sale.591.com.tw']")
            if not link_el:
                continue

            href = link_el.get("href", "").strip()
            if href.startswith("//"):
                href = "https:" + href
            elif href.startswith("/"):
                href = "https://sale.591.com.tw" + href

            title_el = card.select_one(".houseList-item-title, [class*='title']")
            title = title_el.get_text(" ", strip=True) if title_el else link_el.get_text(" ", strip=True)
            if not title:
                continue

            price_el = card.select_one(".houseList-item-price, [class*='price']")
            price_text = price_el.get_text(" ", strip=True) if price_el else ""
            total_price = parse_number(price_text)

            full_text = card.get_text(" | ", strip=True)

            # 從卡片文字中擷取常見欄位
            age_match = re.search(r"(\d+(?:\.\d+)?)\s*年", full_text)
            area_match = re.search(r"(\d+(?:\.\d+)?)\s*坪", full_text)
            unit_match = re.search(r"(\d+(?:\.\d+)?)\s*萬/坪", full_text)
            layout_match = re.search(r"(\d+房\d*廳?\d*衛?)", full_text)
            floor_match = re.search(r"(\d+F/\d+F|\d+樓/\d+樓)", full_text)

            age = float(age_match.group(1)) if age_match else None
            if CONFIG["max_age_years"] is not None and age is not None:
                if age > CONFIG["max_age_years"]:
                    continue

            # 產生唯一鍵值
            id_match = re.search(r"(\d{6,})", href)
            item_id = f"591_{id_match.group(1)}" if id_match else f"591_{abs(hash(href))}"

            results.append({
                "id": item_id,
                "station_id": station["id"],
                "station_name": station["name"],
                "source": "591",
                "title": title,
                "total_price": total_price,
                "unit_price": float(unit_match.group(1)) if unit_match else None,
                "area": float(area_match.group(1)) if area_match else None,
                "age": age,
                "layout": layout_match.group(1) if layout_match else "",
                "floor": floor_match.group(1) if floor_match else "",
                "url": href,
                "first_seen": TODAY_STR,
                "last_seen": TODAY_STR,
            })

        return results, "ok"
    except Exception as e:
        print(f"[591] {station['name']} 抓取異常: {e}")
        return results, f"error: {type(e).__name__}"


def scrape_yungching(page, station: dict) -> tuple[list[dict], str]:
    """抓取永慶房仲網（新北市，最新上架排序）"""
    results = []
    keyword = station["keywords"][0]
    url = f"https://buy.yungching.com.tw/region/新北市-_c/?kw={quote(keyword)}&od=40"

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(4500)
        html = page.content()
        soup = BeautifulSoup(html, "html.parser")

        cards = soup.select("li.m-list-item, .item-info, [class*='list-item']")
        if not cards:
            return results, "empty_or_blocked"

        for card in cards[: CONFIG["max_items_per_station"]]:
            link_el = card.select_one("a[href*='/house/']")
            if not link_el:
                continue

            href = link_el.get("href", "").strip()
            if href.startswith("/"):
                href = "https://buy.yungching.com.tw" + href

            title = link_el.get("title") or link_el.get_text(" ", strip=True)
            if not title:
                continue

            full_text = card.get_text(" | ", strip=True)
            price_el = card.select_one(".price-num, .price, [class*='price']")
            total_price = parse_number(price_el.get_text(" ", strip=True) if price_el else "")

            age_match = re.search(r"(\d+(?:\.\d+)?)\s*年", full_text)
            area_match = re.search(r"(?:建坪|建物|權狀)?\s*(\d+(?:\.\d+)?)\s*坪", full_text)
            layout_match = re.search(r"(\d+房\d*廳?\d*衛?)", full_text)
            floor_match = re.search(r"(\d+~\d+/\d+樓|\d+/\d+樓)", full_text)

            age = float(age_match.group(1)) if age_match else None
            if CONFIG["max_age_years"] is not None and age is not None:
                if age > CONFIG["max_age_years"]:
                    continue

            id_match = re.search(r"/house/(\d+)", href)
            item_id = f"yc_{id_match.group(1)}" if id_match else f"yc_{abs(hash(href))}"

            area = float(area_match.group(1)) if area_match else None
            unit_price = round(total_price / area, 1) if (total_price and area and area > 0) else None

            results.append({
                "id": item_id,
                "station_id": station["id"],
                "station_name": station["name"],
                "source": "永慶房屋",
                "title": title,
                "total_price": total_price,
                "unit_price": unit_price,
                "area": area,
                "age": age,
                "layout": layout_match.group(1) if layout_match else "",
                "floor": floor_match.group(1) if floor_match else "",
                "url": href,
                "first_seen": TODAY_STR,
                "last_seen": TODAY_STR,
            })

        return results, "ok"
    except Exception as e:
        print(f"[永慶] {station['name']} 抓取異常: {e}")
        return results, f"error: {type(e).__name__}"


def main():
    existing_data = load_existing_data()
    existing_map = {item["id"]: item for item in existing_data.get("listings", [])}
    source_status = {}
    fetched_items = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            locale="zh-TW",
            viewport={"width": 1366, "height": 900},
        )
        page = context.new_page()

        for station in CONFIG["stations"]:
            items_591, status_591 = scrape_591(page, station)
            source_status[f"591_{station['id']}"] = status_591
            fetched_items.extend(items_591)
            time.sleep(2)

            items_yc, status_yc = scrape_yungching(page, station)
            source_status[f"yungching_{station['id']}"] = status_yc
            fetched_items.extend(items_yc)
            time.sleep(2)

        browser.close()

    # 合併新舊資料，保留首次發現日期以辨識「今日新上架」
    for item in fetched_items:
        item_id = item["id"]
        if item_id in existing_map:
            old = existing_map[item_id]
            item["first_seen"] = old.get("first_seen", TODAY_STR)
        existing_map[item_id] = item

    # 清除超過保留天數的舊資料
    cutoff_date = (datetime.now(TZ_TW) - timedelta(days=CONFIG["keep_days"])).strftime("%Y-%m-%d")
    merged_list = [
        item for item in existing_map.values()
        if item.get("last_seen", TODAY_STR) >= cutoff_date
    ]

    # 依首次發現日期（新到舊）與總價排序
    merged_list.sort(
        key=lambda x: (x.get("first_seen", ""), -(x.get("total_price") or 999999)),
        reverse=True,
    )

    output = {
        "last_updated": NOW_ISO,
        "today": TODAY_STR,
        "source_status": source_status,
        "listings": merged_list,
    }

    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"完成更新：共 {len(merged_list)} 筆物件，今日抓取 {len(fetched_items)} 筆。")


if __name__ == "__main__":
    main()
