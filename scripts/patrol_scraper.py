#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
雙北新店與優惠查詢網站 - 路線 B：全網自動海巡＋Gemini API 清洗腳本 (scripts/patrol_scraper.py)

支援模式：
1. --mode birthday：
   - 搜尋當月（若今天 >= 25 號則自動搜下個月）的 Google News RSS（並搭配直接新聞連結全文擷取）
     關鍵字：「雙北 壽星優惠」、「台北 餐廳 生日優惠」、「壽星 吃到飽 買一送一」，
     加上 PTT Lifeismoney（省錢板）標題含「壽星／生日」的近期文章。
   - 呼叫 Gemini API (google-genai SDK, gemini-2.5-flash, JSON Structured Output)：
     拆出【優惠內容】、【事前準備】、【使用門檻】，店名括號標註（當月壽星／當日壽星／當週壽星），
     目標整理 35～60 筆寫入 data/birthday_deals.json (data_source="birthday_patrol")。

2. --mode daily：
   - 抓取 PTT Lifeismoney（省錢板，帶 over18=1 cookie）最新幾頁標題含「[情報]」且推文數 >= 20（含「爆」）的熱門文章，
     以及 Google News RSS「台北 新開幕 優惠／買一送一」近 48 小時新聞。
   - 呼叫 Gemini API 清洗、去重、剔除已過期與非雙北（線上網購／全台連鎖除外）項目，
     保留最新 30 筆未過期情報寫入 data/patrol_deals.json (data_source="ptt_patrol")。
"""

from __future__ import annotations

import argparse
import calendar
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from pydantic import BaseModel, Field

# 匯入現有 fetch_deals.py 的台灣時區、日期解析與雙北捷運站提取工具，確保輸出格式 100% 相容
SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from fetch_deals import (  # noqa: E402
    TAIPEI_TZ,
    extract_categories,
    extract_mrt_stations,
    parse_activity_date,
)

BIRTHDAY_OUTPUT_PATH = ROOT_DIR / "data" / "birthday_deals.json"
DAILY_OUTPUT_PATH = ROOT_DIR / "data" / "patrol_deals.json"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
}

REQUEST_TIMEOUT = 10
PTT_BASE_URL = "https://www.ptt.cc"


# ==============================================================================
# Gemini JSON Structured Output Schema (Pydantic BaseModel)
# ==============================================================================
class StructuredDealItem(BaseModel):
    category: str = Field(
        description="活動主分類，請填：『壽星優惠』、『新開幕』、『快閃店』或『限時優惠』擇一。"
    )
    brand_key: str = Field(
        description="純品牌或店名簡稱（不含括號與活動詞，供去重比對用，例如『王品牛排』、『星巴克』、『馬辣頂級麻辣鴛鴦火鍋』）。"
    )
    title: str = Field(
        description=(
            "顯示標題（店名或品牌＋重點短標）。"
            "若為 birthday 壽星模式，務必在店名後以括號標註適用壽星資格，例如："
            "『薄多義 Bite 2 Eat（當日壽星）』、『肉多多火鍋（當月壽星）』、『某某餐廳（當週壽星）』。"
        )
    )
    birthday_scopes: list[str] = Field(
        default_factory=list,
        description=(
            "若為壽星優惠，請填入適用資格陣列，元素僅限『當月壽星』、『當日壽星』、『當週壽星』（若當月與當日皆有不同方案可同時填入）。"
            "非壽星優惠請填空陣列 []。"
        ),
    )
    location: str = Field(
        description=(
            "雙北門市地點、商圈或鄰近捷運站（例如『台北市信義區松壽路（捷運市政府站／台北101/世貿站）』、"
            "『雙北各門市（全台連鎖）』、『線上網購／全台門市適用』）。"
        )
    )
    offer_content: str = Field(
        description="以客觀、精煉條列式重寫的【優惠內容】重點（嚴禁照抄媒體原文段落，請濃縮數字、品項與折扣核心）。"
    )
    prep_requirements: str = Field(
        default="",
        description=(
            "【事前準備】條件（例如：需下載並註冊品牌 APP、加入官方 LINE 好友領券、須於生日前一個月完成會員註冊、"
            "需提前 1～3 天電話或線上訂位、攜帶本人身分證件正本等）。若無特殊事前準備可留空字串。"
        ),
    )
    usage_threshold: str = Field(
        default="",
        description=(
            "【使用門檻】與限制（例如：需 2～4 人同行、每人低消 500 元、限平日內用、10% 服務費另計、不得與其他優惠併用等）。"
            "若無特別門檻可留空字串。"
        ),
    )
    date_raw: str = Field(
        description=(
            "活動起訖日期字串（請優先使用 YYYY/MM/DD 格式，例如『2026/12/01–2026/12/31』、"
            "『即日起–2026/12/25』、『2026/12/15 開幕』；若為全年常態壽星方案未標截止日可寫『2026/12 當月適用（依官方公告為準）』）。"
        )
    )
    source_index: int = Field(
        description="對應輸入素材清單中的編號 [SOURCE_ID]（整數，必須對應真實存在的素材編號以利綁定正確原始連結）。"
    )
    source_label: str = Field(
        description="來源媒體或社群名稱（例如『PTT 省錢板』、『食尚玩家』、『美人圈』、『WalkerLand 窩客島』、『ETtoday』等）。"
    )


class StructuredDealsBatch(BaseModel):
    deals: list[StructuredDealItem] = Field(
        description="清洗、去重且確認未過期、雙北或全台／網購適用的優惠清單。"
    )


# ==============================================================================
# 網路爬蟲模組（具備完整 Timeout 與單站失敗自動容錯降級）
# ==============================================================================
def _build_session(with_ptt_cookie: bool = False) -> requests.Session:
    sess = requests.Session()
    sess.headers.update(DEFAULT_HEADERS)
    if with_ptt_cookie:
        sess.cookies.set("over18", "1", domain="www.ptt.cc")
        sess.cookies.set("over18", "1", domain=".ptt.cc")
    return sess


def _clean_article_text(html_text: str, max_chars: int = 4500) -> str:
    """從新聞網頁 HTML 提取乾淨正文，剔除 script/style/nav/footer 雜訊。"""
    if not html_text:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "svg", "header", "footer", "nav", "aside", "form"]):
        tag.decompose()

    # 優先鎖定常見台灣媒體正文容器
    candidates = soup.select(
        "article, main, .article-content, .article-body, .story, .post-content, "
        "#article_body, .news-detail, .entry-content, [itemprop='articleBody']"
    )
    target_node = max(candidates, key=lambda el: len(el.get_text(strip=True))) if candidates else soup.body
    if target_node is None:
        return ""

    lines: list[str] = []
    for line in target_node.get_text("\n").splitlines():
        cleaned = re.sub(r"\s+", " ", line).strip()
        if len(cleaned) >= 6:
            lines.append(cleaned)

    joined = "\n".join(lines)
    return joined[:max_chars]


def _fetch_url_text_safely(session: requests.Session, url: str, max_chars: int = 4500) -> tuple[str, str]:
    """
    安全抓取單一新聞網址正文，回傳 (final_url, body_text)。
    若遇防火牆擋爬 (403/429)、SSL 錯誤或 Timeout，自動回傳空字串不中斷主流程。
    """
    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        if resp.status_code != 200:
            return url, ""
        # Google News JS 轉址頁無法由純 requests 解開正文，回傳空字串改用 RSS 摘要
        if "news.google.com" in resp.url and "DotsSplashUi" in resp.text:
            return resp.url, ""
        resp.encoding = resp.apparent_encoding or "utf-8"
        body = _clean_article_text(resp.text, max_chars=max_chars)
        return resp.url, body
    except Exception:
        return url, ""


def _parse_rss_pubdate(pub_str: str) -> Optional[datetime]:
    if not pub_str:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(pub_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TAIPEI_TZ)
        return dt.astimezone(TAIPEI_TZ)
    except Exception:
        return None


def scrape_google_news_rss(
    queries: list[str],
    max_items_per_query: int = 10,
    within_hours: Optional[int] = None,
    now_taipei: Optional[datetime] = None,
    fetch_full_text: bool = True,
    max_chars_per_article: int = 4000,
) -> list[dict[str, Any]]:
    """
    透過 Google News RSS 搜尋新聞，並容錯嘗試抓取內文（若擋爬或為 JS 轉址則自動降級使用 RSS 標題＋摘要）。
    """
    session = _build_session()
    collected: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    cutoff_dt = (now_taipei - timedelta(hours=within_hours)) if (within_hours and now_taipei) else None

    for q in queries:
        encoded_q = urllib.parse.quote(q)
        rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        try:
            resp = session.get(rss_url, timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200:
                print(f"[warn] Google News RSS 查詢狀態碼 {resp.status_code}（關鍵字：{q}），自動跳過。")
                continue
            root = ET.fromstring(resp.content)
        except Exception as exc:
            print(f"[warn] Google News RSS 讀取失敗（關鍵字：{q}）：{exc}，自動跳過。")
            continue

        count = 0
        for item in root.findall(".//item"):
            if count >= max_items_per_query:
                break
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_date_str = (item.findtext("pubDate") or "").strip()
            desc_html = (item.findtext("description") or "").strip()
            source_el = item.find("source")
            source_name = (source_el.text.strip() if source_el is not None and source_el.text else "")

            if not raw_title or not link:
                continue

            # 從 Google News 標題尾端拆出媒體名（如 "... - 食尚玩家"）
            clean_title = raw_title
            if not source_name and " - " in raw_title:
                 clean_title, source_name = raw_title.rsplit(" - ", 1)
                 clean_title = clean_title.strip()
                 source_name = source_name.strip()

            norm_title_key = re.sub(r"\W+", "", clean_title.lower())[:28]
            if not norm_title_key or norm_title_key in seen_titles:
                continue

            pub_dt = _parse_rss_pubdate(pub_date_str)
            if cutoff_dt and pub_dt and pub_dt < cutoff_dt:
                continue

            seen_titles.add(norm_title_key)
            desc_text = BeautifulSoup(html.unescape(desc_html), "html.parser").get_text(" ", strip=True)

            body_text = ""
            final_url = link
            if fetch_full_text:
                final_url, body_text = _fetch_url_text_safely(session, link, max_chars=max_chars_per_article)

            content_for_llm = body_text if len(body_text) > len(desc_text) + 80 else f"{clean_title}\n{desc_text}"
            collected.append(
                {
                    "origin": "google_news_rss",
                    "title": clean_title,
                    "url": final_url,
                    "source_label": source_name or "新聞報導",
                    "published_at": pub_dt.strftime("%Y-%m-%d %H:%M") if pub_dt else pub_date_str,
                    "content": content_for_llm,
                }
            )
            count += 1

    return collected


def scrape_bing_news_rss_fulltext(
    queries: list[str],
    max_items_per_query: int = 6,
    within_hours: Optional[int] = None,
    now_taipei: Optional[datetime] = None,
    max_chars_per_article: int = 12000,
    must_contain_any: Optional[tuple[str, ...]] = None,
) -> list[dict[str, Any]]:
    """
    補充新聞全文管道：透過公開新聞 RSS 取得真實原始媒體網址並下載完整懶人包內文
    （解決 Google News CBMi 轉址頁無法直接展開 30+ 家壽星餐廳懶人包內文的限制）。
    若任一媒體擋爬則自動退回 RSS 摘要，絕不影響流程。
    """
    session = _build_session()
    collected: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    cutoff_dt = (now_taipei - timedelta(hours=within_hours)) if (within_hours and now_taipei) else None

    for q in queries:
        encoded_q = urllib.parse.quote(q)
        rss_url = f"https://www.bing.com/news/search?q={encoded_q}&format=rss&mkt=zh-TW"
        try:
            resp = session.get(rss_url, timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.content)
        except Exception:
            continue

        count = 0
        for item in root.findall(".//item"):
            if count >= max_items_per_query:
                break
            title = (item.findtext("title") or "").strip()
            raw_link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "").strip()
            pub_str = (item.findtext("pubDate") or "").strip()

            if not title or not raw_link:
                continue
            if must_contain_any and not any(kw in f"{title} {desc}" for kw in must_contain_any):
                continue

            # 解開 apiclick.aspx?...&url=https%3A%2F%2F... 中的真實媒體網址
            parsed_q = urllib.parse.parse_qs(urllib.parse.urlparse(raw_link).query)
            direct_url = parsed_q.get("url", [raw_link])[0].strip()
            if not direct_url.startswith(("http://", "https://")) or direct_url in seen_urls:
                continue

            pub_dt = _parse_rss_pubdate(pub_str)
            if cutoff_dt and pub_dt and pub_dt < cutoff_dt:
                continue

            seen_urls.add(direct_url)

            # 嘗試辨識來源媒體名
            source_name = ""
            for child in item:
                if child.tag.lower().endswith("source") and child.text:
                    source_name = child.text.strip()
                    break
            if not source_name:
                host = urllib.parse.urlparse(direct_url).netloc.lower().replace("www.", "")
                source_name = host or "新聞懶人包"

            final_url, body_text = _fetch_url_text_safely(session, direct_url, max_chars=max_chars_per_article)
            content_for_llm = body_text if len(body_text) >= 120 else f"{title}\n{desc}"

            collected.append(
                {
                    "origin": "news_fulltext",
                    "title": title,
                    "url": final_url if final_url.startswith("http") else direct_url,
                    "source_label": source_name,
                    "published_at": pub_dt.strftime("%Y-%m-%d %H:%M") if pub_dt else pub_str,
                    "content": content_for_llm,
                }
            )
            count += 1

    return collected


def _parse_ptt_push_score(nrec_text: str) -> int:
    """解析 PTT 推文數：'爆' -> 100，正整數 '20'..'99' -> int，'X1' 或空白 -> 0。"""
    t = (nrec_text or "").strip()
    if t == "爆":
        return 100
    if t.isdigit():
        return int(t)
    return 0


def _fetch_ptt_post_body(session: requests.Session, post_url: str, max_chars: int = 3500) -> str:
    """抓取單篇 PTT 文章內文與前幾則高價值推文補充（如優惠碼、提前結束回報）。"""
    try:
        resp = session.get(post_url, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return ""
        soup = BeautifulSoup(resp.text, "html.parser")
        main_el = soup.find(id="main-content")
        if main_el is None:
            return ""

        # 先擷取前 8 則「推」文作為網友補充參考
        pushes: list[str] = []
        for push_div in main_el.select("div.push"):
            tag_el = push_div.select_one(".push-tag")
            content_el = push_div.select_one(".push-content")
            if tag_el and "推" in tag_el.get_text() and content_el:
                p_txt = content_el.get_text(strip=True).lstrip(": ").strip()
                if p_txt and len(pushes) < 8:
                    pushes.append(f"網友推文補充：{p_txt}")
            push_div.decompose()

        for meta in main_el.select(".article-metaline, .article-metaline-right"):
            meta.decompose()

        raw_body = main_el.get_text("\n")
        # 截掉「※ 發信站: 批踢踢實業坊」之後的簽名檔與系統資訊
        if "※ 發信站:" in raw_body:
            raw_body = raw_body.split("※ 發信站:", 1)[0]

        cleaned_lines = [line.strip() for line in raw_body.splitlines() if line.strip()]
        body_str = "\n".join(cleaned_lines)
        if pushes:
            body_str += "\n" + "\n".join(pushes)
        return body_str[:max_chars]
    except Exception:
        return ""


def scrape_ptt_lifeismoney_hot(
    max_pages: int = 6,
    min_push: int = 20,
    max_posts: int = 24,
) -> list[dict[str, Any]]:
    """
    daily 模式：抓取 PTT Lifeismoney（省錢板，帶 over18=1 cookie）最新幾頁
    標題含「[情報]」且推文數 >= 20（含「爆」）的熱門文章。
    """
    session = _build_session(with_ptt_cookie=True)
    current_url = f"{PTT_BASE_URL}/bbs/Lifeismoney/index.html"
    candidates: list[dict[str, Any]] = []
    seen_links: set[str] = set()

    for _ in range(max_pages):
        try:
            resp = session.get(current_url, timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200:
                print(f"[warn] PTT 省錢板列表回傳 HTTP {resp.status_code}，停止翻頁。")
                break
            soup = BeautifulSoup(resp.text, "html.parser")
        except Exception as exc:
            print(f"[warn] PTT 省錢板列表連線失敗：{exc}，自動跳過。")
            break

        # 由下往上（最新文章在頁面底部）檢視列表項目
        entries = soup.select("div.r-ent")
        for ent in reversed(entries):
            title_a = ent.select_one("div.title a")
            if title_a is None:
                continue
            title = title_a.get_text(strip=True)
            href = (title_a.get("href") or "").strip()
            if not href or "[情報]" not in title or title.startswith("Re:"):
                continue

            nrec_el = ent.select_one("div.nrec")
            push_score = _parse_ptt_push_score(nrec_el.get_text(strip=True) if nrec_el else "")
            if push_score < min_push:
                continue

            full_url = urllib.parse.urljoin(PTT_BASE_URL, href)
            if full_url in seen_links:
                continue
            seen_links.add(full_url)

            date_el = ent.select_one("div.meta div.date")
            post_date = date_el.get_text(strip=True) if date_el else ""

            candidates.append(
                {
                    "title": title,
                    "url": full_url,
                    "push_score": push_score,
                    "post_date": post_date,
                }
            )

        # 尋找「‹ 上頁」按鈕繼續往前翻
        prev_link = None
        for btn in soup.select("div.btn-group-paging a.btn"):
            if "上頁" in btn.get_text():
                prev_href = btn.get("href")
                if prev_href:
                    prev_link = urllib.parse.urljoin(PTT_BASE_URL, prev_href)
                break
        if not prev_link or len(candidates) >= max_posts:
            break
        current_url = prev_link
        time.sleep(0.25)

    results: list[dict[str, Any]] = []
    for item in candidates[:max_posts]:
        body = _fetch_ptt_post_body(session, item["url"])
        push_tag = "爆" if item["push_score"] >= 100 else f"{item['push_score']}推"
        results.append(
            {
                "origin": "ptt_lifeismoney",
                "title": item["title"],
                "url": item["url"],
                "source_label": f"PTT 省錢板（{push_tag}）",
                "published_at": item["post_date"],
                "content": f"標題：{item['title']}（{push_tag}）\n{body}" if body else item["title"],
            }
        )
        time.sleep(0.15)

    return results


def scrape_ptt_lifeismoney_birthday(max_posts: int = 16) -> list[dict[str, Any]]:
    """
    birthday 模式：搜尋 PTT Lifeismoney 標題含「壽星」或「生日」的近期討論／情報文章。
    """
    session = _build_session(with_ptt_cookie=True)
    keywords = ["壽星", "生日"]
    candidates: list[dict[str, Any]] = []
    seen_links: set[str] = set()

    for kw in keywords:
        search_url = f"{PTT_BASE_URL}/bbs/Lifeismoney/search?q={urllib.parse.quote(kw)}"
        try:
            resp = session.get(search_url, timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
        except Exception as exc:
            print(f"[warn] PTT 省錢板搜尋「{kw}」失敗：{exc}，自動跳過。")
            continue

        for ent in soup.select("div.r-ent"):
            title_a = ent.select_one("div.title a")
            if title_a is None:
                continue
            title = title_a.get_text(strip=True)
            href = (title_a.get("href") or "").strip()
            if not href or any(skip in title for skip in ("[公告]", "[刪除]", "水桶")):
                continue

            full_url = urllib.parse.urljoin(PTT_BASE_URL, href)
            if full_url in seen_links:
                continue
            seen_links.add(full_url)

            nrec_el = ent.select_one("div.nrec")
            push_score = _parse_ptt_push_score(nrec_el.get_text(strip=True) if nrec_el else "")
            date_el = ent.select_one("div.meta div.date")
            post_date = date_el.get_text(strip=True) if date_el else ""

            candidates.append(
                {
                    "title": title,
                    "url": full_url,
                    "push_score": push_score,
                    "post_date": post_date,
                }
            )

    results: list[dict[str, Any]] = []
    for item in candidates[:max_posts]:
        body = _fetch_ptt_post_body(session, item["url"], max_chars=4000)
        results.append(
            {
                "origin": "ptt_lifeismoney_birthday",
                "title": item["title"],
                "url": item["url"],
                "source_label": "PTT 省錢板",
                "published_at": item["post_date"],
                "content": f"標題：{item['title']}\n{body}" if body else item["title"],
            }
        )
        time.sleep(0.15)

    return results


# ==============================================================================
# Gemini API 呼叫與清洗組裝邏輯
# ==============================================================================
def get_target_birthday_year_month(now_taipei: datetime) -> tuple[int, int]:
    """若今天 >= 25 號則鎖定下個月，否則鎖定當月。"""
    if now_taipei.day >= 25:
        if now_taipei.month == 12:
            return now_taipei.year + 1, 1
        return now_taipei.year, now_taipei.month + 1
    return now_taipei.year, now_taipei.month


def build_sources_context(raw_articles: list[dict[str, Any]], max_total_chars: int = 120000) -> str:
    """將抓回來的多篇新聞與 PTT 文章編號打包成結構化素材區塊，供 Gemini 引用 [SOURCE_ID]。"""
    blocks: list[str] = []
    used_chars = 0
    for idx, art in enumerate(raw_articles):
        block = (
            f"=== [SOURCE_ID: {idx}] ===\n"
            f"來源媒體：{art['source_label']}\n"
            f"發布時間：{art['published_at']}\n"
            f"文章標題：{art['title']}\n"
            f"原始網址：{art['url']}\n"
            f"內文摘錄：\n{art['content']}\n"
        )
        if used_chars + len(block) > max_total_chars:
            break
        blocks.append(block)
        used_chars += len(block)
    return "\n".join(blocks)


def call_gemini_structured_cleaning(
    api_key: str,
    mode: str,
    raw_articles: list[dict[str, Any]],
    now_taipei: datetime,
) -> list[StructuredDealItem]:
    """使用新版 google-genai SDK 呼叫 gemini-2.5-flash 並啟用 JSON Structured Output。"""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    today_str = now_taipei.strftime("%Y-%m-%d")
    sources_blob = build_sources_context(raw_articles)

    if mode == "birthday":
        target_y, target_m = get_target_birthday_year_month(now_taipei)
        last_day = calendar.monthrange(target_y, target_m)[1]
        default_month_range = f"{target_y}/{target_m:02d}/01–{target_y}/{target_m:02d}/{last_day:02d}"
        prompt = f"""你是專業的「雙北美食與壽星優惠情報編輯」。
目前台灣時間（Asia/Taipei）：{today_str}，本次整理目標月份為：{target_y} 年 {target_m} 月壽星優惠。

請仔細閱讀下方爬蟲收集到的多篇壽星懶人包新聞與 PTT 省錢板文章素材，進行跨來源去重、查核與結構化改寫，目標整理出 **35～60 筆** 高價值、真實存在於上述素材中的壽星優惠項目（請盡可能從懶人包長文中把各家連鎖餐飲、火鍋、燒肉、吃到飽、牛排、義式料理、咖啡甜點的壽星方案完整拆解出來，不要只挑前幾家）。

【嚴格遵守規則】：
1. 時效與地區過濾（Asia/Taipei）：
   - 剔除明確已於 {today_str} 前過期截止的舊年度活動。若為常態／當月適用之壽星方案且未寫特定結束日，date_raw 請填「{default_month_range}」。
   - 僅保留「台北市／新北市有門市」、「全台連鎖餐飲／通路」或「線上網購／APP 全台適用」的品牌；明確僅限中南部／東部／離島單店（如僅限高雄某獨立店、僅限台中某飯店）請剔除。
2. 跨來源去重合併：同一品牌若在多篇懶人包重複出現，請合併成最完整的一筆（同時涵蓋當月與當日方案亦可寫清楚）。
3. 客觀條列重寫：嚴禁照抄媒體原文句子，請用精煉、客觀的資訊體重新整理數字、品項與條件。
4. 壽星專屬欄位規範（極重要）：
   - `category` 一律填「壽星優惠」。
   - `title` 必須在店名／品牌後方加上括號標註壽星資格，例如：「王品牛排（當月壽星）」、「薄多義 Bite 2 Eat（當日壽星）」、「金色三麥（當日壽星）」、「某某品牌（當週壽星）」（若當月與當日皆有可標「（當月／當日壽星）」）。
   - `birthday_scopes` 陣列請依實情填入 `["當月壽星"]`、`["當日壽星"]` 或 `["當週壽星"]`（可複選）。
   - 務必清楚拆出三段資訊：
     * `offer_content`（【優惠內容】：送什麼餐點／幾折／幾歲送幾隻蝦或幾片肉等具體優惠）
     * `prep_requirements`（【事前準備】：務必標明是否需「加 LINE 好友」、「下載品牌 APP」、「前一個月／生日前幾天註冊會員領券」、「提前電話／線上訂位」、「攜帶身分證件」等條件！）
     * `usage_threshold`（【使用門檻】：幾人同行、低消金額、平假日限制、服務費計算等）
5. 來源綁定：`source_index` 必須填入該資訊所屬的 `[SOURCE_ID: N]` 整數編號 `N`，不可捏造。

【原始爬蟲素材】：
{sources_blob}
"""
    else:
        prompt = f"""你是專業的「雙北新店與省錢優惠情報編輯」。
目前台灣時間（Asia/Taipei）：{today_str}。

請閱讀下方從 PTT Lifeismoney（省錢板熱門情報）與 Google News 近 48 小時新聞抓回的素材，萃取並整理出最新、最實用的省錢優惠與雙北新開幕／快閃情報（最多精選 30 筆）。

【嚴格遵守規則】：
1. 時效與地區過濾（Asia/Taipei）：
   - 嚴格判斷活動起訖日，凡截止日早於 {today_str}（已過期）或推文明確回報「已結束／已額滿截止」的活動一律剔除！尚未開始的未來活動（開跑日 > {today_str}）務必保留並正確填寫 `date_raw`（如 `2026/12/10–2026/12/15`）。
   - 剔除非雙北的單一外縣市地區活動（例如僅限台南／高雄／台中的單店活動）；但「雙北門市」、「全台連鎖超商／速食／餐飲／量販」以及「全台通用線上網購／外送優惠碼／行動支付優惠」皆須保留！
   - 剔除與消費優惠／新店無關的純閒聊或無實質優惠文章。
2. 跨來源去重合併：同一品牌同一檔活動若同時出現在 PTT 與新聞，請合併為資訊最完整的一筆（優先保留具體優惠代碼、價格與限制）。
3. 客觀條列重寫：嚴禁照抄原文段落，請以客觀精煉字句重寫 `offer_content`；若活動需要「下載 APP 領券」、「加 LINE」、「輸入優惠碼」、「提前訂位」等動作，請填入 `prep_requirements`（【事前準備】）；若有低消、限量或通路門檻請填入 `usage_threshold`（【使用門檻】）。
4. 分類規範：`category` 請依性質填「限時優惠」、「新開幕」或「快閃店」（若同時為壽星活動才填「壽星優惠」）。
5. 來源綁定：`source_index` 必須填入對應素材的 `[SOURCE_ID: N]` 整數編號 `N`。

【原始爬蟲素材】：
{sources_blob}
"""

    env_model = os.environ.get("GEMINI_MODEL", "").strip()
    candidate_models = (
        [env_model]
        if env_model
        else ["gemini-2.5-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite"]
    )

    response = None
    last_err: Optional[Exception] = None
    for model_name in candidate_models:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=StructuredDealsBatch,
                    temperature=0.2,
                    max_output_tokens=65536,
                ),
            )
            print(f"[patrol_scraper] 成功使用模型：{model_name}")
            break
        except Exception as err:
            err_msg = str(err)
            last_err = err
            if any(code in err_msg for code in ("404", "NOT_FOUND", "no longer available", "429", "RESOURCE_EXHAUSTED")):
                print(f"[warn] 模型 {model_name} 無法使用（{err_msg[:110]}...），自動切換備援模型...")
                continue
            raise

    if response is None:
        raise RuntimeError(f"所有候選 Gemini 模型皆呼叫失敗：{last_err}")

    if getattr(response, "parsed", None) is not None and isinstance(response.parsed, StructuredDealsBatch):
        return response.parsed.deals

    raw_json_text = (response.text or "").strip()
    if not raw_json_text:
        return []
    data = json.loads(raw_json_text)
    batch = StructuredDealsBatch.model_validate(data)
    return batch.deals


def _normalize_dedup_key(brand_or_title: str) -> str:
    """產生品牌／標題標準化去重鍵值。"""
    s = (brand_or_title or "").lower().strip()
    s = re.sub(r"[（(][^()（）]*(?:當月|當日|當週|壽星)[^()（）]*[)）]", "", s)
    s = re.sub(r"[\s\W_]+", "", s)
    return s[:24]


def _normalize_birthday_scopes(item: StructuredDealItem) -> list[str]:
    valid_scopes = ("當月壽星", "當日壽星", "當週壽星")
    scopes: list[str] = []
    for sc in item.birthday_scopes:
        for vs in valid_scopes:
            if vs in sc and vs not in scopes:
                scopes.append(vs)

    combined_text = f"{item.title} {item.offer_content} {item.prep_requirements}"
    if not scopes:
        for vs in valid_scopes:
            if vs[:2] in combined_text and vs not in scopes:
                scopes.append(vs)
    if not scopes:
        scopes.append("當月壽星")
    return scopes


def _ensure_birthday_title_tag(title: str, scopes: list[str]) -> str:
    t = title.strip()
    if any(k in t for k in ("當月壽星", "當日壽星", "當週壽星")):
        return t
    short_label = "／".join(s.replace("壽星", "") for s in scopes) + "壽星"
    return f"{t}（{short_label}）"


def _compose_highlight(offer_content: str, prep_req: str, threshold: str, is_birthday: bool) -> str:
    """將結構化三欄位組裝為相容前端渲染的 highlight 字串，確保【事前準備】能被前端獨立偵測渲染。"""
    offer = (offer_content or "").strip()
    prep = (prep_req or "").strip()
    thresh = (threshold or "").strip()

    if is_birthday:
        parts = [f"【優惠內容】{offer}" if offer else ""]
        parts.append(f"【事前準備】{prep or '請攜帶本人有效身分證件，詳洽門市公告'}")
        if thresh:
            parts.append(f"【使用門檻】{thresh}")
        return "\n".join(p for p in parts if p)

    # daily 模式：若有事前準備或門檻也一併結構化標出，觸發前端醒目提醒框
    parts = [offer]
    if prep:
        parts.append(f"【事前準備】{prep}")
    if thresh:
        parts.append(f"【使用門檻】{thresh}")
    return "\n".join(p for p in parts if p)


def convert_structured_items_to_deals(
    items: list[StructuredDealItem],
    raw_articles: list[dict[str, Any]],
    mode: str,
    now_taipei: datetime,
) -> list[dict[str, Any]]:
    """將 Gemini 結構化輸出轉換為與 data/deals.json 100% 相容的格式，並執行二次時效與捷運站解析。"""
    today = now_taipei.date()
    is_birthday_mode = mode == "birthday"
    data_source = "birthday_patrol" if is_birthday_mode else "ptt_patrol"

    deals: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    for idx, item in enumerate(items, start=1):
        date_info = parse_activity_date(item.date_raw, today)
        if date_info["is_expired"]:
            continue

        dedup_key = _normalize_dedup_key(item.brand_key or item.title)
        if not is_birthday_mode:
            # daily 模式同品牌若有不同商品活動，加入標題前綴避免過度誤刪
            dedup_key = _normalize_dedup_key(item.title)
        if not dedup_key or dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        # 綁定真實來源網址
        source_url = ""
        source_label = (item.source_label or "").strip()
        if 0 <= item.source_index < len(raw_articles):
            art = raw_articles[item.source_index]
            source_url = art.get("url", "")
            if not source_label:
                source_label = art.get("source_label", "公開情報")
        if not source_label:
            source_label = "壽星優惠情報" if is_birthday_mode else "PTT／新聞海巡"

        if is_birthday_mode or item.category == "壽星優惠":
            b_scopes = _normalize_birthday_scopes(item)
            final_title = _ensure_birthday_title_tag(item.title, b_scopes)
            primary_cat = "壽星優惠"
            categories = ["壽星優惠"]
            raw_cat = "壽星優惠"
        else:
            b_scopes = []
            final_title = item.title.strip()
            primary_cat, categories = extract_categories(item.category)
            raw_cat = item.category.strip() or primary_cat

        location_str = item.location.strip() or "雙北各門市／全台適用"
        mrt_details = extract_mrt_stations(location_str)
        highlight_str = _compose_highlight(
            item.offer_content,
            item.prep_requirements,
            item.usage_threshold,
            is_birthday=(primary_cat == "壽星優惠"),
        )

        stable_seed = f"{data_source}|{final_title}|{item.date_raw}"
        deal_id = hashlib.sha1(stable_seed.encode("utf-8")).hexdigest()[:10]

        deals.append(
            {
                "id": deal_id,
                "row_number": 1000 - idx,
                "data_source": data_source,
                "brand_key": (item.brand_key or "").strip(),
                "category": primary_cat,
                "categories": categories,
                "raw_category": raw_cat,
                "birthday_scopes": b_scopes,
                "title": final_title,
                "location": location_str,
                "mrt_stations": [s["name"] for s in mrt_details],
                "mrt_details": mrt_details,
                "highlight": highlight_str,
                "offer_content": (item.offer_content or "").strip(),
                "prep_requirements": (item.prep_requirements or "").strip(),
                "usage_threshold": (item.usage_threshold or "").strip(),
                "date_raw": item.date_raw.strip() or "詳見官方公告",
                "status": date_info["status"],
                "start_date": date_info["start_date"],
                "end_date": date_info["end_date"],
                "is_upcoming": date_info["is_upcoming"],
                "days_until_start": date_info["days_until_start"],
                "upcoming_badge": date_info["upcoming_badge"],
                "days_remaining": date_info["days_remaining"],
                "is_expiring_soon": date_info["is_expiring_soon"],
                "expiry_badge": date_info["expiry_badge"],
                "source_url": source_url if source_url.startswith(("http://", "https://")) else "",
                "source_label": source_label,
                "source_raw": source_label,
            }
        )

    return deals


def merge_with_existing_daily_deals(
    new_deals: list[dict[str, Any]],
    existing_path: Path,
    now_taipei: datetime,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """
    daily 模式：將本次新抓到的未過期情報置頂，並與既有 patrol_deals.json 中仍未過期的舊情報去重合併，
    保留最新 30 筆未過期情報。
    """
    today = now_taipei.date()
    merged: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    for d in new_deals:
        key = _normalize_dedup_key(d.get("title", ""))
        if key and key not in seen_keys:
            seen_keys.add(key)
            merged.append(d)

    if existing_path.exists():
        try:
            old_payload = json.loads(existing_path.read_text(encoding="utf-8"))
            for old_d in old_payload.get("deals", []):
                key = _normalize_dedup_key(old_d.get("title", ""))
                if not key or key in seen_keys:
                    continue
                recheck = parse_activity_date(old_d.get("date_raw", ""), today)
                if recheck["is_expired"]:
                    continue
                # 同步更新倒數狀態（例如昨天是「搶先預告 1 天後開跑」，今天自動變成「進行中」）
                old_d.update(
                    {
                        "status": recheck["status"],
                        "start_date": recheck["start_date"],
                        "end_date": recheck["end_date"],
                        "is_upcoming": recheck["is_upcoming"],
                        "days_until_start": recheck["days_until_start"],
                        "upcoming_badge": recheck["upcoming_badge"],
                        "days_remaining": recheck["days_remaining"],
                        "is_expiring_soon": recheck["is_expiring_soon"],
                        "expiry_badge": recheck["expiry_badge"],
                    }
                )
                seen_keys.add(key)
                merged.append(old_d)
        except Exception:
            pass

    return merged[:limit]


def has_meaningful_changes(old_payload: Optional[dict[str, Any]], new_payload: dict[str, Any]) -> bool:
    if not old_payload:
        return True
    return old_payload.get("deals") != new_payload.get("deals") or old_payload.get("stats") != new_payload.get("stats")


def collect_raw_articles(mode: str, now_taipei: datetime) -> list[dict[str, Any]]:
    """依模式執行多管道防呆爬蟲並回傳合併後的原始素材清單。"""
    articles: list[dict[str, Any]] = []

    if mode == "birthday":
        target_y, target_m = get_target_birthday_year_month(now_taipei)
        print(f"[patrol_scraper] 啟動 birthday 模式（鎖定 {target_y} 年 {target_m} 月壽星優惠）...")

        gnews_queries = [
            f"{target_y} {target_m}月 雙北 壽星優惠",
            "雙北 壽星優惠",
            f"{target_m}月 台北 餐廳 生日優惠",
            "台北 餐廳 生日優惠",
            "壽星 吃到飽 買一送一",
        ]
        fulltext_queries = [
            f"{target_y} {target_m}月 壽星優惠 餐廳 懶人包",
            "雙北 壽星優惠 餐廳 懶人包",
            "台北 生日優惠 餐廳 買一送一 壽星",
            "當月壽星 當日壽星 吃到飽 優惠",
        ]

        fulltext_news = scrape_bing_news_rss_fulltext(
            fulltext_queries,
            max_items_per_query=8,
            now_taipei=now_taipei,
            max_chars_per_article=12000,
            must_contain_any=("壽星", "生日"),
        )
        print(f"  - 新聞懶人包全文擷取：{len(fulltext_news)} 篇")
        articles.extend(fulltext_news)

        gnews_items = scrape_google_news_rss(
            gnews_queries,
            max_items_per_query=8,
            now_taipei=now_taipei,
            fetch_full_text=False,
        )
        print(f"  - Google News RSS 搜尋：{len(gnews_items)} 篇")
        articles.extend(gnews_items)

        ptt_bday = scrape_ptt_lifeismoney_birthday(max_posts=14)
        print(f"  - PTT Lifeismoney 壽星／生日文章：{len(ptt_bday)} 篇")
        articles.extend(ptt_bday)

    else:
        print("[patrol_scraper] 啟動 daily 模式（PTT 省錢板熱門情報 ＋ 近 48 小時雙北新店優惠新聞）...")

        ptt_hot = scrape_ptt_lifeismoney_hot(max_pages=6, min_push=20, max_posts=24)
        print(f"  - PTT Lifeismoney ([情報] 且 >=20推/爆)：{len(ptt_hot)} 篇")
        articles.extend(ptt_hot)

        daily_queries_gnews = [
            "台北 新開幕 優惠 when:2d",
            "台北 買一送一 when:2d",
            "雙北 快閃店 優惠 when:2d",
        ]
        gnews_daily = scrape_google_news_rss(
            daily_queries_gnews,
            max_items_per_query=10,
            within_hours=54,
            now_taipei=now_taipei,
            fetch_full_text=False,
        )
        print(f"  - Google News RSS 近 48 小時新聞：{len(gnews_daily)} 篇")
        articles.extend(gnews_daily)

        daily_queries_full = [
            "台北 新開幕 買一送一",
            "雙北 限時優惠 買一送一",
        ]
        full_daily = scrape_bing_news_rss_fulltext(
            daily_queries_full,
            max_items_per_query=5,
            within_hours=54,
            now_taipei=now_taipei,
            max_chars_per_article=3500,
        )
        print(f"  - 近期新聞全文補充：{len(full_daily)} 篇")
        articles.extend(full_daily)

    return articles


def main() -> int:
    parser = argparse.ArgumentParser(description="全網自動海巡＋Gemini API 結構化優惠清洗腳本")
    parser.add_argument(
        "--mode",
        choices=["birthday", "daily"],
        required=True,
        help="執行模式：birthday（每月壽星懶人包）或 daily（每日 PTT 省錢板＋最新優惠新聞）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="選填：自訂輸出 JSON 路徑",
    )
    parser.add_argument(
        "--dry-run-scrape",
        action="store_true",
        help="僅測試爬蟲抓取（不呼叫 Gemini API），檢視抓回的篇數與字數。",
    )
    parser.add_argument(
        "--force-timestamp",
        action="store_true",
        help="即使內容未變動仍強制更新 updated_at 時間戳。",
    )
    args = parser.parse_args()

    load_dotenv(ROOT_DIR / ".env")
    now_taipei = datetime.now(TAIPEI_TZ)

    raw_articles = collect_raw_articles(args.mode, now_taipei)
    if not raw_articles:
        print("[warn] 本次未抓取到任何可用外部文章素材，保留既有 JSON 資料不覆寫。")
        return 0

    if args.dry_run_scrape:
        total_chars = sum(len(a.get("content", "")) for a in raw_articles)
        print(f"[dry-run] 爬蟲測試成功！共取得 {len(raw_articles)} 篇素材，總字數 {total_chars:,} 字。")
        for sample in raw_articles[:5]:
            print(f"  * [{sample['source_label']}] {sample['title'][:48]} ({len(sample['content'])} chars)")
        return 0

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or api_key in ("你的金鑰", "YOUR_API_KEY", "YOUR_GEMINI_API_KEY"):
        print(
            "\n[環境設定提醒] 尚未設定有效的 GEMINI_API_KEY！\n"
            "請在專案根目錄建立 `.env` 檔案（可複製 `.env.example`），並填入：\n"
            "GEMINI_API_KEY=您的真實金鑰\n",
            file=sys.stderr,
        )
        return 2

    print(f"[patrol_scraper] 正在呼叫 Gemini API (gemini-2.5-flash) 清洗 {len(raw_articles)} 篇素材...")
    structured_items = call_gemini_structured_cleaning(
        api_key=api_key,
        mode=args.mode,
        raw_articles=raw_articles,
        now_taipei=now_taipei,
    )
    print(f"[patrol_scraper] Gemini 回傳 {len(structured_items)} 筆結構化項目，進行本地時效與捷運站二次校驗...")

    deals = convert_structured_items_to_deals(
        items=structured_items,
        raw_articles=raw_articles,
        mode=args.mode,
        now_taipei=now_taipei,
    )

    output_path = args.output or (BIRTHDAY_OUTPUT_PATH if args.mode == "birthday" else DAILY_OUTPUT_PATH)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if args.mode == "daily":
        deals = merge_with_existing_daily_deals(deals, output_path, now_taipei, limit=30)
    else:
        deals = deals[:60]

    if not deals:
        print("[warn] 清洗後無有效未過期項目，保留既有 JSON 檔案避免清空前端資料。")
        return 0

    expiring_cnt = sum(1 for d in deals if d.get("is_expiring_soon"))
    upcoming_cnt = sum(1 for d in deals if d.get("is_upcoming"))
    ongoing_cnt = len(deals) - expiring_cnt - upcoming_cnt
    data_source = "birthday_patrol" if args.mode == "birthday" else "ptt_patrol"

    payload: dict[str, Any] = {
        "updated_at": now_taipei.isoformat(timespec="seconds"),
        "updated_at_display": now_taipei.strftime("%Y/%m/%d %H:%M"),
        "timezone": "Asia/Taipei",
        "mode": args.mode,
        "data_source": data_source,
        "stats": {
            "total_active": len(deals),
            "ongoing": ongoing_cnt,
            "expiring_soon": expiring_cnt,
            "upcoming": upcoming_cnt,
            "raw_articles_scanned": len(raw_articles),
        },
        "deals": deals,
    }

    old_payload: Optional[dict[str, Any]] = None
    if output_path.exists():
        try:
            old_payload = json.loads(output_path.read_text(encoding="utf-8"))
        except Exception:
            old_payload = None

    if not args.force_timestamp and old_payload and not has_meaningful_changes(old_payload, payload):
        print(f"[patrol_scraper] {output_path.name} 資料無實質變動（共 {len(deals)} 筆），略過覆寫。")
        return 0

    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"[patrol_scraper] 成功寫入 {output_path}！"
        f"共 {len(deals)} 筆（進行中 {ongoing_cnt}｜即將到期 {expiring_cnt}｜搶先預告 {upcoming_cnt}）｜"
        f"更新時間：{payload['updated_at_display']} (Asia/Taipei)"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        print(f"\n[patrol_scraper 執行錯誤] {exc}\n", file=sys.stderr)
        sys.exit(1)
