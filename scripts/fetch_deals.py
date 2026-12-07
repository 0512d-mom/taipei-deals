#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
雙北新店與優惠查詢網站 - 資料擷取與清洗腳本 (scripts/fetch_deals.py)

功能：
1. 透過公開 Google 試算表 CSV 匯出網址下載最新資料，並同步解析 XLSX 匯出中的 =HYPERLINK()／儲存格超連結，
   確保「官方或新聞來源」即使是以超連結公式嵌入也能完整取出真實網址（並自動過濾個人 Gmail 內部連結保護隱私）。
2. 以台灣時區 (Asia/Taipei, UTC+8) 解析中文自然語言「活動起訖日期」：
   - 支援「即日起–YYYY/M/D」、「M/D–M/D」、「12/5 開幕」、多段分號子句（如「門市優惠至 12/6；APP 至 12/12」）與括號補充說明。
   - 智慧推算跨年年份（例如 12 月看到「12/20–1/15」或「即日起–1/10」自動推算為隔年 1 月）。
   - 明確已過期（所有子句截止日皆 < 今日）的活動自動過濾；無法判斷截止日（如「12/5 開幕」、「未載明起訖日」）則保留。
3. 自動標記「3 天內到期」（0 <= 剩餘天數 <= 3）與提取雙北捷運站關鍵字（含官方路線代表色）。
4. 輸出成 data/deals.json。
"""

from __future__ import annotations

import argparse
import calendar
import csv
import hashlib
import http.cookiejar
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        TAIPEI_TZ = ZoneInfo("Asia/Taipei")
    except ZoneInfoNotFoundError:
        TAIPEI_TZ = timezone(timedelta(hours=8), name="Asia/Taipei")
except ImportError:
    TAIPEI_TZ = timezone(timedelta(hours=8), name="Asia/Taipei")


SHEET_ID = "1O223rhbgFr0rH59C6eFsoFtpmRNXXmbGH-LCYrtqJ44"
DEFAULT_CSV_URLS = [
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv",
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/gviz/tq?tqx=out:csv",
]
DEFAULT_XLSX_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=xlsx"

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_PATH = ROOT_DIR / "data" / "deals.json"

# 雙北捷運（北捷、新北捷運環狀線/輕軌、機捷雙北段）車站與路線色碼對照
MRT_LINES: dict[str, list[str]] = {
    "BL": [
        "頂埔", "永寧", "土城", "海山", "亞東醫院", "府中", "板橋", "新埔", "江子翠",
        "龍山寺", "西門", "台北車站", "善導寺", "忠孝新生", "忠孝復興", "忠孝敦化",
        "國父紀念館", "市政府", "永春", "後山埤", "昆陽", "南港", "南港展覽館",
    ],
    "R": [
        "淡水", "紅樹林", "竹圍", "關渡", "忠義", "復興崗", "新北投", "北投", "奇岩",
        "唭哩岸", "石牌", "明德", "芝山", "士林", "劍潭", "圓山", "民權西路", "雙連",
        "中山", "台北車站", "台大醫院", "中正紀念堂", "東門", "大安森林公園", "大安",
        "信義安和", "台北101/世貿", "世貿", "台北101", "象山",
    ],
    "G": [
        "新店", "新店區公所", "七張", "小碧潭", "大坪林", "景美", "萬隆", "公館",
        "台電大樓", "古亭", "中正紀念堂", "小南門", "西門", "北門", "中山",
        "松江南京", "南京復興", "台北小巨蛋", "小巨蛋", "南京三民", "松山",
    ],
    "O": [
        "南勢角", "景安", "永安市場", "頂溪", "古亭", "東門", "忠孝新生", "松江南京",
        "行天宮", "中山國小", "民權西路", "大橋頭", "台北橋", "菜寮", "三重",
        "先嗇宮", "頭前庄", "新莊", "輔大", "丹鳳", "迴龍",
        "三重國小", "三和國中", "徐匯中學", "三民高中", "蘆洲",
    ],
    "BR": [
        "動物園", "木柵", "萬芳社區", "萬芳醫院", "辛亥", "麟光", "六張犁", "科技大樓",
        "大安", "忠孝復興", "南京復興", "中山國中", "松山機場", "大直", "劍南路",
        "西湖", "港墘", "文德", "內湖", "大湖公園", "葫洲", "東湖", "南港軟體園區",
        "南港展覽館",
    ],
    "Y": [
        "大坪林", "十四張", "秀朗橋", "景平", "景安", "中和", "橋和", "中原",
        "板新", "板橋", "新埔民生", "頭前庄", "幸福", "新北產業園區",
    ],
    "A": [
        "台北車站", "三重", "新北產業園區", "新莊副都心", "泰山", "泰山貴和",
    ],
    "LRT": [
        "竿蓁林", "淡金鄧公", "淡江大學", "淡金北新", "新市一路", "淡水行政中心",
        "濱海義山", "濱海沙崙", "淡海新市鎮", "崁頂", "淡水漁人碼頭", "台北海洋大學", "沙崙",
        "雙城", "玫瑰中國城", "台北小城", "耕莘安康院區", "景文科大", "安康", "陽光運動公園", "新和國小",
    ],
}

STATION_ALIAS_MAP: dict[str, str] = {
    "101": "台北101/世貿",
    "台北101": "台北101/世貿",
    "世貿": "台北101/世貿",
    "台北101世貿": "台北101/世貿",
    "小巨蛋": "台北小巨蛋",
    "北車": "台北車站",
    "國館": "國父紀念館",
}

STATION_TO_LINES: dict[str, list[str]] = {}
for _line_code, _stations in MRT_LINES.items():
    for _st in _stations:
        canonical = STATION_ALIAS_MAP.get(_st, _st)
        STATION_TO_LINES.setdefault(canonical, [])
        if _line_code not in STATION_TO_LINES[canonical]:
            STATION_TO_LINES[canonical].append(_line_code)

ALL_KNOWN_STATION_TOKENS = sorted(
    set(list(STATION_TO_LINES.keys()) + list(STATION_ALIAS_MAP.keys())),
    key=len,
    reverse=True,
)

DISTRICT_OR_AREA_HOMONYM_STATIONS = {
    "南港", "松山", "內湖", "板橋", "新店", "士林", "北投", "淡水",
    "木柵", "景美", "新莊", "中和", "土城", "三重", "蘆洲", "泰山", "大安",
}

NON_MRT_STATION_WORDS = {
    "網站", "官方網站", "全站", "本站", "首站", "第一站", "下一站", "終點站",
    "加油站", "休息站", "服務站", "工作站", "充電站", "回收站", "情報站", "駐站",
    "派出所站",
}

KNOWN_MEDIA_DOMAINS: dict[str, str] = {
    "supertaste.tvbs.com.tw": "食尚玩家",
    "tvbs.com.tw": "TVBS",
    "beauty321.com": "美人圈",
    "marieclaire.com.tw": "美麗佳人",
    "udn.com": "聯合新聞網",
    "ettoday.net": "ETtoday",
    "popdaily.com.tw": "PopDaily",
    "walkerland.com.tw": "WalkerLand 窩客島",
    "nownews.com": "NOWnews",
    "ltn.com.tw": "自由時報",
    "chinatimes.com": "中時新聞網",
    "ctee.com.tw": "工商時報",
    "businesstoday.com.tw": "今周刊",
    "upmedia.mg": "上報 UpMedia",
    "bnext.com.tw": "數位時代",
    "shoppingdesign.com.tw": "Shopping Design",
    "niusnews.com": "妞新聞",
    "peoplenews.tw": "民報",
    "ctinews.com": "中天新聞網",
    "zeekmagazine.com": "ZEEK 玩家誌",
    "instagram.com": "Instagram",
    "facebook.com": "Facebook",
    "threads.net": "Threads",
}

# 過濾不應公開在靜態網站上的私人信箱連結網域
PRIVATE_URL_HOSTS = {"mail.google.com", "inbox.google.com"}

FULLWIDTH_TRANSLATION = str.maketrans(
    "０１２３４５６７８９／－～〜：（）　；",
    "0123456789/-~~:() ;",
)

OPENING_OR_NON_EXPIRY_KEYWORDS = (
    "開幕", "新開幕", "重新開幕", "試營運", "登場", "開賣", "上市", "開跑",
    "進駐", "回歸", "起", "開始", "正式開幕", "盛大開幕", "新登場",
    "收信", "未載明", "開放", "預約", "訂位",
)
EXPLICIT_END_KEYWORDS = (
    "止", "截止", "到期", "結束", "最後",
)
SINGLE_DAY_KEYWORDS = (
    "限定一日", "一日限定", "當日限定", "快閃一日", "單日", "當日",
)
INDEFINITE_KEYWORDS = (
    "常態", "長期", "常駐", "售完為止", "送完為止", "兌完為止", "無限期", "持續", "未載明起訖",
)


def _build_http_opener() -> urllib.request.OpenerDirector:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [
        (
            "User-Agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
    ]
    return opener


def fetch_csv_text(urls: list[str], timeout: int = 20) -> str:
    """從公開 Google 試算表下載 CSV 文字，支援 Cookie 重導向與清楚的錯誤提示。"""
    opener = _build_http_opener()
    last_error: Optional[Exception] = None

    for url in urls:
        try:
            req = urllib.request.Request(
                url,
                headers={"Accept": "text/csv,text/plain,application/octet-stream,*/*"},
            )
            with opener.open(req, timeout=timeout) as resp:
                raw_bytes = resp.read()
                content_type = resp.headers.get("Content-Type", "")
                text = raw_bytes.decode("utf-8-sig", errors="replace")

                if "text/html" in content_type.lower() or text.lstrip().startswith("<!DOCTYPE html"):
                    raise PermissionError(
                        f"Google 試算表回傳了 HTML 登入頁面而非 CSV（網址：{url}）。"
                        "請確認試算表共用權限已設為「知道連結的任何人 -> 檢視者」。"
                    )
                return text
        except urllib.error.HTTPError as err:
            last_error = err
            if err.code in (401, 403):
                continue
        except Exception as err:
            last_error = err

    if isinstance(last_error, urllib.error.HTTPError) and last_error.code in (401, 403):
        raise PermissionError(
            f"無法讀取 Google 試算表（HTTP {last_error.code} {last_error.reason}）。\n"
            "原因：該試算表目前為「限制存取」，未登入的程式與 GitHub Actions 無法下載 CSV。\n"
            "解決方式：請開啟 Google 試算表 -> 點擊右上角「共用 (Share)」-> "
            "將「一般存取權」由「限制」改為「知道連結的任何人 (Anyone with the link)」（角色：檢視者）。"
        ) from last_error

    raise RuntimeError(f"下載 Google 試算表 CSV 失敗：{last_error}") from last_error


def _col_letters_to_index(col_letters: str) -> int:
    """將 Excel 欄位字母（如 'A' -> 0, 'G' -> 6, 'AA' -> 26）轉為 0-based 索引。"""
    idx = 0
    for ch in col_letters.upper():
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def fetch_xlsx_hyperlinks(xlsx_url: str, timeout: int = 20) -> dict[tuple[int, int], str]:
    """
    從公開 Google 試算表的 XLSX 匯出提取儲存格超連結（含 =HYPERLINK("url","label") 公式與原生超連結）。
    回傳：{(row_number_1_based, col_index_0_based): "https://..."}
    完全使用 Python 標準函式庫 (zipfile + xml.etree.ElementTree)，免安裝第三方套件。
    """
    opener = _build_http_opener()
    links: dict[tuple[int, int], str] = {}

    try:
        with opener.open(xlsx_url, timeout=timeout) as resp:
            xlsx_bytes = resp.read()
    except Exception:
        return links

    ns = {
        "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    }

    try:
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
            if "xl/worksheets/sheet1.xml" not in zf.namelist():
                return links

            # 1. 讀取原生 hyperlink relationship 對照表（若有）
            rel_targets: dict[str, str] = {}
            rel_path = "xl/worksheets/_rels/sheet1.xml.rels"
            if rel_path in zf.namelist():
                rel_root = ET.fromstring(zf.read(rel_path))
                for rel in rel_root:
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "")
                    if rid and target.startswith(("http://", "https://")):
                        rel_targets[rid] = target

            sheet_root = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))

            # 2. 解析 =HYPERLINK("https://...", "顯示文字") 公式
            for row_el in sheet_root.findall(".//main:sheetData/main:row", ns):
                for cell_el in row_el.findall("main:c", ns):
                    cell_ref = cell_el.attrib.get("r", "")
                    m_ref = re.match(r"^([A-Z]+)(\d+)$", cell_ref)
                    if not m_ref:
                        continue
                    col_idx = _col_letters_to_index(m_ref.group(1))
                    row_num = int(m_ref.group(2))

                    f_el = cell_el.find("main:f", ns)
                    if f_el is not None and f_el.text and "HYPERLINK" in f_el.text.upper():
                        m_url = re.search(r'HYPERLINK\(\s*"(https?://[^"]+)"', f_el.text, re.IGNORECASE)
                        if m_url:
                            links[(row_num, col_idx)] = m_url.group(1).strip()

            # 3. 解析原生 <hyperlinks><hyperlink ref="G2" r:id="rId1"/></hyperlinks>
            for hl_el in sheet_root.findall(".//main:hyperlinks/main:hyperlink", ns):
                cell_ref = hl_el.attrib.get("ref", "")
                rid = hl_el.attrib.get(f"{{{ns['r']}}}id", "")
                m_ref = re.match(r"^([A-Z]+)(\d+)$", cell_ref)
                if m_ref and rid in rel_targets:
                    col_idx = _col_letters_to_index(m_ref.group(1))
                    row_num = int(m_ref.group(2))
                    links.setdefault((row_num, col_idx), rel_targets[rid].strip())
    except Exception:
        return links

    return links


def extract_categories(raw_cat: str) -> tuple[str, list[str]]:
    """
    將原始分類對應至前端分類膠囊（新開幕／快閃店／限時優惠）。
    回傳 (primary_category, matched_categories_list)。
    例如：
    - "新開幕（快閃店）" -> primary="快閃店", categories=["快閃店", "新開幕"]
    - "新開幕／限時優惠" -> primary="新開幕", categories=["新開幕", "限時優惠"]
    """
    cleaned = raw_cat.strip()
    if not cleaned:
        return "限時優惠", ["限時優惠"]

    matched: list[str] = []
    has_popup = any(k in cleaned for k in ("快閃", "市集", "POP-UP", "POPUP", "pop-up", "Pop-up", "客座", "企劃", "聯名"))
    has_open = any(k in cleaned for k in ("開幕", "新店", "新開", "進駐", "試營運", "展店"))
    has_deal = any(k in cleaned for k in ("優惠", "折扣", "特價", "買一送一", "買1送1", "促銷", "免費", "贈"))

    # 決定卡片主視覺標籤優先順序：快閃店（最具辨識度） -> 新開幕 -> 限時優惠
    if has_popup:
        matched.append("快閃店")
    if has_open:
        matched.append("新開幕")
    if has_deal:
        matched.append("限時優惠")

    if not matched:
        return cleaned, [cleaned]

    # 若字串以「新開幕／限時優惠」這類明確順序開頭且不含快閃，主分類取第一個出現者
    if not has_popup and has_open and has_deal:
        open_pos = min((cleaned.find(k) for k in ("開幕", "新店", "新開", "試營運") if k in cleaned), default=999)
        deal_pos = min((cleaned.find(k) for k in ("優惠", "折扣", "特價") if k in cleaned), default=999)
        primary = "新開幕" if open_pos <= deal_pos else "限時優惠"
    else:
        primary = matched[0]

    return primary, matched


def _normalize_year(y: int) -> int:
    if 100 <= y <= 199:
        return y + 1911
    if 20 <= y <= 99:
        return 2000 + y
    return y


def _safe_make_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_single_date_token(
    token: str,
    today: date,
    reference_start: Optional[date] = None,
    is_range_end: bool = False,
) -> tuple[Optional[date], bool]:
    """解析單一日期片段，回傳 (date_obj, has_explicit_year)。"""
    s = token.strip()
    if not s:
        return None, False

    if "年底" in s:
        m_year = re.search(r"(\d{2,4})\s*年?底", s)
        yr = _normalize_year(int(m_year.group(1))) if m_year else today.year
        return date(yr, 12, 31), bool(m_year)

    m_month_end = re.search(r"(?:(\d{2,4})\s*[年/.\-])?\s*(\d{1,2})\s*月(底|末)", s)
    if m_month_end:
        raw_y, raw_m = m_month_end.group(1), int(m_month_end.group(2))
        if 1 <= raw_m <= 12:
            if raw_y:
                yr = _normalize_year(int(raw_y))
                last_day = calendar.monthrange(yr, raw_m)[1]
                return _safe_make_date(yr, raw_m, last_day), True
            yr = today.year
            last_day = calendar.monthrange(yr, raw_m)[1]
            cand = _safe_make_date(yr, raw_m, last_day)
            if cand and is_range_end and reference_start and cand < reference_start:
                yr += 1
                last_day = calendar.monthrange(yr, raw_m)[1]
                cand = _safe_make_date(yr, raw_m, last_day)
            elif cand and is_range_end and (today - cand).days > 180:
                yr += 1
                last_day = calendar.monthrange(yr, raw_m)[1]
                cand = _safe_make_date(yr, raw_m, last_day)
            return cand, False

    m_ymd = re.search(
        r"(\d{3,4})\s*(?:[年/.\-])\s*(\d{1,2})\s*(?:[月/.\-])\s*(\d{1,2})\s*日?",
        s,
    )
    if m_ymd:
        yr = _normalize_year(int(m_ymd.group(1)))
        mo = int(m_ymd.group(2))
        da = int(m_ymd.group(3))
        return _safe_make_date(yr, mo, da), True

    m_md = re.search(r"(?<!\d)(\d{1,2})\s*(?:[月/.\-])\s*(\d{1,2})\s*日?(?!\d)", s)
    if m_md:
        mo = int(m_md.group(1))
        da = int(m_md.group(2))
        if not (1 <= mo <= 12 and 1 <= da <= 31):
            return None, False

        if is_range_end and reference_start is not None:
            cand = _safe_make_date(reference_start.year, mo, da)
            if cand is not None and cand < reference_start:
                cand = _safe_make_date(reference_start.year + 1, mo, da)
            return cand, False

        cand = _safe_make_date(today.year, mo, da)
        if cand is None:
            cand = _safe_make_date(today.year + 1, mo, da)
            return cand, False

        diff_days = (cand - today).days
        if diff_days < -180:
            next_yr_cand = _safe_make_date(today.year + 1, mo, da)
            if next_yr_cand:
                cand = next_yr_cand
        elif diff_days > 180 and not is_range_end:
            prev_yr_cand = _safe_make_date(today.year - 1, mo, da)
            if prev_yr_cand:
                cand = prev_yr_cand

        return cand, False

    return None, False


def _parse_date_clause(clause: str, today: date) -> tuple[Optional[date], Optional[date], bool]:
    """
    解析單一子句，回傳 (start_date, end_date, is_open_ended)。
    is_open_ended=True 代表該子句屬於無截止日的常駐開幕／試營運／未載明起訖日。
    """
    s = clause.strip()
    if not s:
        return None, None, False

    # 移除時間區間（例如 10:00–18:00、20:00）與倒數提示詞（如 3 天內截止），避免干擾日期解析
    s = re.sub(r"\b\d{1,2}:\d{2}(?:\s*[~～\-–—至到]\s*\d{1,2}:\d{2})?\b", " ", s)
    s = re.sub(r"\d+\s*(?:天|日|個月|週)內(?:截止|到期)?", " ", s)
    s = re.sub(r"\s+", " ", s).strip()

    # 若含頓號連接兩段（例如「領券 12/6–12/7、兌換至 2026/12/09」），以最後一個有效截止段或最晚段為主
    if "、" in s and any(k in s for k in ("至", "到", "~", "–", "—")):
        sub_clauses = [sc.strip() for sc in s.split("、") if sc.strip()]
        if len(sub_clauses) > 1:
            parsed_subs = [_parse_date_clause(sc, today) for sc in sub_clauses]
            starts = [p[0] for p in parsed_subs if p[0] is not None]
            ends = [p[1] for p in parsed_subs if p[1] is not None]
            open_ended = any(p[2] for p in parsed_subs)
            return (min(starts) if starts else None), (max(ends) if ends else None), open_ended

    range_norm = re.sub(r"[–—―~]+", " ~ ", s)
    range_norm = re.sub(r"(即日起|即起|今日起|現在)\s*(?:至|到|-|\s)\s*", r"\1 ~ ", range_norm)
    range_norm = re.sub(r"\s*(?:至|到)\s*", " ~ ", range_norm)
    range_norm = re.sub(
        r"(\d{1,2}[/.\月]\d{1,2}日?)\s*-\s*(\d{2,4}[/.\年]\d{1,2}[/.\月]\d{1,2}日?|\d{1,2}[/.\月]\d{1,2}日?)",
        r"\1 ~ \2",
        range_norm,
    )

    if " ~ " in range_norm:
        parts = [p.strip() for p in range_norm.split(" ~ ") if p.strip()]
        if len(parts) >= 2:
            left, right = parts[0], parts[-1]
            if any(k in left for k in ("即日起", "即起", "今日起", "現在")):
                start_dt = today
            else:
                start_dt, _ = _parse_single_date_token(left, today, is_range_end=False)
                # 若左半部其實只是「門市優惠」之類的說明文字（無日期），代表是「門市優惠至 YYYY/M/D」
                if start_dt is None:
                    start_dt = None

            end_dt, _ = _parse_single_date_token(
                right,
                today,
                reference_start=start_dt,
                is_range_end=True,
            )
            if end_dt is not None:
                return start_dt, end_dt, False
            if any(k in right for k in INDEFINITE_KEYWORDS):
                return start_dt, None, True
        elif len(parts) == 1:
            # 例如開頭就是「至 2026/12/31」切完只剩一段
            end_dt, _ = _parse_single_date_token(parts[0], today, is_range_end=True)
            if end_dt is not None:
                return None, end_dt, False

    has_end_kw = any(k in s for k in EXPLICIT_END_KEYWORDS)
    has_single_day_kw = any(k in s for k in SINGLE_DAY_KEYWORDS)
    has_open_kw = any(k in s for k in OPENING_OR_NON_EXPIRY_KEYWORDS)
    has_indef_kw = any(k in s for k in INDEFINITE_KEYWORDS)

    date_mentions = list(
        re.finditer(
            r"\d{3,4}\s*[年/.\-]\s*\d{1,2}\s*[月/.\-]\s*\d{1,2}\s*日?|"
            r"(?<!\d)\d{1,2}\s*[月/.]\s*\d{1,2}\s*日?(?!\d)|"
            r"(?:(\d{2,4})\s*[年/.\-])?\s*\d{1,2}\s*月(?:底|末)|"
            r"(?:\d{2,4}\s*)?年底",
            s,
        )
    )

    if len(date_mentions) >= 2:
        first_dt, _ = _parse_single_date_token(date_mentions[0].group(0), today, is_range_end=False)
        last_dt, _ = _parse_single_date_token(
            date_mentions[-1].group(0),
            today,
            reference_start=first_dt,
            is_range_end=True,
        )
        if has_indef_kw or (has_open_kw and not has_end_kw and not has_single_day_kw):
            return first_dt, None, True
        return first_dt, last_dt, False

    if len(date_mentions) == 1:
        single_dt, _ = _parse_single_date_token(
            date_mentions[0].group(0),
            today,
            is_range_end=has_end_kw,
        )
        if has_single_day_kw:
            return single_dt, single_dt, False
        if has_end_kw:
            return None, single_dt, False
        if has_open_kw or has_indef_kw:
            return single_dt, None, True
        return single_dt, single_dt, False

    return None, None, True


def parse_activity_date(raw_text: str, today: date) -> dict[str, Any]:
    """
    解析「活動起訖日期」中文自然語言字串，自動區分以下狀態：
    - expired       : 明確已過期（所有具截止日子句皆 < 今日，且無常駐子句） -> 將被過濾
    - upcoming      : 尚未開始（搶先預告，所有未過期子句的起始日皆 > 今日） -> 保留並計算距離開跑天數
    - expiring_soon : 即將到期（已開跑，且最近有效截止日 0 <= 剩餘天數 <= 3）
    - ongoing       : 進行中（已開跑，且無截止日或剩餘天數 > 3）
    """
    raw = (raw_text or "").strip()
    result: dict[str, Any] = {
        "status": "ongoing",
        "start_date": None,
        "end_date": None,
        "is_expired": False,
        "is_upcoming": False,
        "days_until_start": None,
        "upcoming_badge": None,
        "is_expiring_soon": False,
        "days_remaining": None,
        "expiry_badge": None,
    }
    if not raw:
        return result

    norm = raw.translate(FULLWIDTH_TRANSLATION)
    norm = re.sub(r"\(\s*[一二三四五六日天]\s*\)", " ", norm)
    norm = re.sub(r"(?:週|星期|禮拜)[一二三四五六日天](?:至(?:週|星期|禮拜)[一二三四五六日天])?", " ", norm)

    paren_notes = re.findall(r"\(([^()]*)\)", norm)
    main_text = re.sub(r"\([^()]*\)", " ", norm).strip()
    if not main_text:
        main_text = " ; ".join(paren_notes)

    clauses = [c.strip() for c in main_text.split(";") if c.strip()]
    parsed_clauses = [_parse_date_clause(c, today) for c in clauses]

    starts = [st for st, _, _ in parsed_clauses if st is not None]
    ends = [ed for _, ed, _ in parsed_clauses if ed is not None]
    has_open_ended = any(oe for _, _, oe in parsed_clauses)

    note_active_ends: list[date] = []
    if has_open_ended and not ends and paren_notes:
        for note in paren_notes:
            for nc in note.split(";"):
                _, n_end, n_oe = _parse_date_clause(nc, today)
                if n_end is not None and not n_oe and n_end >= today:
                    note_active_ends.append(n_end)

    if starts:
        result["start_date"] = min(starts).isoformat()

    # 篩選出尚未過期的子句（常駐無截止日，或截止日 >= 今日）
    non_expired_clauses = [
        (st, ed, oe)
        for st, ed, oe in parsed_clauses
        if oe or ed is None or ed >= today
    ]

    if ends and not non_expired_clauses and not has_open_ended:
        # 所有子句皆有明確截止日且皆 < 今日 -> 已過期
        latest_past_end = max(ends)
        result["status"] = "expired"
        result["end_date"] = latest_past_end.isoformat()
        result["days_remaining"] = (latest_past_end - today).days
        result["is_expired"] = True
        return result

    # 檢查是否屬於「尚未開始（搶先預告）」：所有未過期子句皆有明確起始日，且起始日皆 > 今日
    if non_expired_clauses and all(st is not None and st > today for st, _, _ in non_expired_clauses):
        future_starts = [st for st, _, _ in non_expired_clauses if st is not None]
        earliest_start = min(future_starts)
        days_to_start = (earliest_start - today).days

        result["status"] = "upcoming"
        result["start_date"] = earliest_start.isoformat()
        result["is_upcoming"] = True
        result["days_until_start"] = days_to_start
        result["upcoming_badge"] = f"搶先預告（{days_to_start} 天後開跑）"

        active_ends = [ed for _, ed, _ in non_expired_clauses if ed is not None and ed >= today]
        candidate_ends = active_ends if active_ends else note_active_ends
        if candidate_ends:
            latest_end = max(candidate_ends)
            result["end_date"] = latest_end.isoformat()
            result["days_remaining"] = (latest_end - today).days
        return result

    # 已開跑活動：區分「即將到期（3天內）」與「進行中」
    active_ends = [ed for ed in ends if ed >= today]
    candidate_ends = active_ends if active_ends else note_active_ends
    if candidate_ends:
        soonest_active_end = min(candidate_ends)
        latest_active_end = max(candidate_ends)
        soonest_days = (soonest_active_end - today).days

        chosen_end = soonest_active_end if (0 <= soonest_days <= 3) else latest_active_end
        days_left = (chosen_end - today).days

        result["end_date"] = chosen_end.isoformat()
        result["days_remaining"] = days_left
        if 0 <= days_left <= 3:
            result["status"] = "expiring_soon"
            result["is_expiring_soon"] = True
            if days_left == 0:
                result["expiry_badge"] = "今天到期"
            elif days_left == 1:
                result["expiry_badge"] = "明天到期"
            else:
                result["expiry_badge"] = f"剩 {days_left} 天到期"

    return result


def extract_mrt_stations(location_text: str) -> list[dict[str, Any]]:
    """從「雙北地點與鄰近捷運站」提取捷運站關鍵字與路線代表色代碼。"""
    text = (location_text or "").translate(FULLWIDTH_TRANSLATION).strip()
    if not text:
        return []

    # 移除中文字與英數之間的排版空白（例如「台北 101/世貿站」->「台北101/世貿站」）
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[A-Za-z0-9])|(?<=[A-Za-z0-9/])\s+(?=[\u4e00-\u9fff])", "", text)

    found_positions: dict[str, int] = {}
    occupied_spans: list[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= os_ or s >= oe_) for os_, oe_ in occupied_spans)

    def _record(canonical: str, pos: int) -> None:
        if canonical not in found_positions or pos < found_positions[canonical]:
            found_positions[canonical] = pos

    for token in ALL_KNOWN_STATION_TOKENS:
        for m in re.finditer(re.escape(token), text):
            s, e = m.span()
            if _overlaps(s, e):
                continue
            if token.isdigit():
                before_ok = s == 0 or not text[s - 1].isdigit()
                after_ok = e == len(text) or not text[e].isdigit()
                if not (before_ok and after_ok):
                    continue
                # 避免把「101 購物中心 5 樓」當成捷運站，除非附近有「捷運」或「站」
                context = text[max(0, s - 6) : min(len(text), e + 6)]
                if "站" not in context and "捷運" not in context:
                    continue

            next_char = text[e : e + 1]
            next_two = text[e : e + 2]
            if next_char in ("路", "街", "區", "市", "縣") or next_two in (
                "北路", "南路", "東路", "西路", "大道", "購物", "大樓", "園區",
            ):
                continue

            # 與行政區同名的兩字車站（如「南港中信金融園區」、「松山文創園區」），須緊鄰「站／捷運／機捷」才視為捷運站
            if token in DISTRICT_OR_AREA_HOMONYM_STATIONS:
                prev_two = text[max(0, s - 2) : s]
                prev_one = text[max(0, s - 1) : s]
                has_station_ctx = (
                    next_char == "站"
                    or prev_two in ("捷運", "機捷")
                    or (prev_one in ("/", "／", "、") and "捷運" in text[max(0, s - 16) : s])
                )
                if not has_station_ctx:
                    continue

            occupied_spans.append((s, e))
            canonical = STATION_ALIAS_MAP.get(token, token)
            _record(canonical, s)

    for m in re.finditer(r"(?:捷運|輕軌|機捷)\s*([\u4e00-\u9fffA-Za-z0-9/]{2,8}?)站", text):
        raw_st = m.group(1).strip()
        if raw_st and f"{raw_st}站" not in NON_MRT_STATION_WORDS:
            canonical = STATION_ALIAS_MAP.get(raw_st, raw_st)
            _record(canonical, m.start())

    for m in re.finditer(r"(?<![\u4e00-\u9fff])([\u4e00-\u9fff]{2,5})站", text):
        full_word = m.group(0)
        raw_st = m.group(1)
        if full_word in NON_MRT_STATION_WORDS or raw_st in ("台北", "新北", "板橋火車", "松山火車", "南港火車"):
            continue
        prefix = text[max(0, m.start() - 2) : m.start()]
        if prefix in ("火車", "高鐵", "公車", "客運", "巴士"):
            continue
        canonical = STATION_ALIAS_MAP.get(raw_st, raw_st)
        if canonical in STATION_TO_LINES:
            _record(canonical, m.start())

    found_canonical = [k for k, _ in sorted(found_positions.items(), key=lambda kv: kv[1])]

    return [
        {
            "name": st if st.endswith("站") else f"{st}站",
            "lines": STATION_TO_LINES.get(st, []),
        }
        for st in found_canonical
    ]


def _is_private_url(url: str) -> bool:
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        return any(host == h or host.endswith("." + h) for h in PRIVATE_URL_HOSTS)
    except Exception:
        return False


def parse_source_field(raw_source: str, fallback_hyperlink: str = "") -> tuple[str, str]:
    """
    從「官方或新聞來源」提取 (source_url, source_label)。
    同時結合 CSV 文字與 XLSX 的 =HYPERLINK() 網址，並過濾個人信箱連結以保護隱私。
    """
    s = (raw_source or "").strip()
    url_match = re.search(r"https?://[^\s)\]>\"'，、]+", s)

    if url_match:
        url = url_match.group(0).rstrip(".,;)")
        remain = (s[: url_match.start()] + " " + s[url_match.end() :]).strip()
        remain = re.sub(r"^[\[\]()（）:：\-—|｜\s]+|[\[\]()（）:：\-—|｜\s]+$", "", remain).strip()
        label = remain
    else:
        url = (fallback_hyperlink or "").strip()
        label = s

    if url and _is_private_url(url):
        url = ""

    if label:
        return url, label

    if url:
        try:
            host = urllib.parse.urlparse(url).netloc.lower()
            if host.startswith("www."):
                host = host[4:]
            for domain, media_name in KNOWN_MEDIA_DOMAINS.items():
                if host == domain or host.endswith("." + domain):
                    return url, media_name
            return url, host or "查看原文"
        except Exception:
            return url, "查看原文"

    return "", "官方／新聞資訊"


def map_columns(headers: list[str]) -> dict[str, int]:
    """
    智慧對應試算表欄位索引。
    特別區分「活動起訖日期」與「記錄日期／更新日期／時間戳記」，避免誤抓記錄日期欄！
    """
    col_map: dict[str, int] = {}

    # 第一輪：精準匹配「活動起訖日期」
    for idx, h in enumerate(headers):
        clean_h = h.strip().lower()
        if any(k in clean_h for k in ("活動", "起訖", "效期", "優惠期間", "活動期間")):
            col_map.setdefault("date_raw", idx)

    # 第二輪：匹配各主要欄位
    for idx, h in enumerate(headers):
        clean_h = h.strip().lower()
        if any(k in clean_h for k in ("記錄日期", "紀錄日期", "建立日期", "時間戳記", "timestamp")):
            col_map.setdefault("recorded_date", idx)
            continue
        if "分類" in clean_h or "類別" in clean_h or "類型" in clean_h:
            col_map.setdefault("category", idx)
        elif any(k in clean_h for k in ("店名", "品牌", "名稱", "標題", "店家")):
            col_map.setdefault("title", idx)
        elif any(k in clean_h for k in ("地點", "捷運", "位置", "地址", "區域")):
            col_map.setdefault("location", idx)
        elif any(k in clean_h for k in ("優惠", "亮點", "內容", "特色", "重點", "介紹")):
            col_map.setdefault("highlight", idx)
        elif "date_raw" not in col_map and any(k in clean_h for k in ("日期", "期間", "時間")):
            col_map.setdefault("date_raw", idx)
        elif any(k in clean_h for k in ("來源", "新聞", "官方", "連結", "網址", "url")):
            col_map.setdefault("source_raw", idx)

    defaults = ["category", "title", "location", "highlight", "date_raw", "source_raw"]
    offset = 1 if "recorded_date" in col_map and col_map["recorded_date"] == 0 else 0
    for pos, key in enumerate(defaults):
        if key not in col_map and (pos + offset) < len(headers):
            col_map[key] = pos + offset
    return col_map


def process_csv_to_deals(
    csv_text: str,
    now_taipei: datetime,
    cell_hyperlinks: Optional[dict[tuple[int, int], str]] = None,
) -> dict[str, Any]:
    """將 CSV 與超連結字典解析、過濾過期活動、標記 3 天內到期與捷運站，產出 JSON 結構。"""
    today = now_taipei.date()
    hyperlinks = cell_hyperlinks or {}

    raw_rows = list(csv.reader(io.StringIO(csv_text)))
    # 保留原始試算表 1-based 列號，確保與 XLSX 儲存格座標 (row_num, col_idx) 精準對齊
    indexed_rows = [
        (sheet_row_num, row)
        for sheet_row_num, row in enumerate(raw_rows, start=1)
        if any(cell.strip() for cell in row)
    ]

    if not indexed_rows:
        return {
            "updated_at": now_taipei.isoformat(timespec="seconds"),
            "updated_at_display": now_taipei.strftime("%Y/%m/%d %H:%M"),
            "timezone": "Asia/Taipei",
            "sheet_id": SHEET_ID,
            "stats": {
                "total_active": 0,
                "ongoing": 0,
                "expiring_soon": 0,
                "upcoming": 0,
                "filtered_expired": 0,
            },
            "deals": [],
        }

    _, headers = indexed_rows[0]
    col_map = map_columns(headers)
    data_rows = indexed_rows[1:]

    active_deals: list[dict[str, Any]] = []
    expired_count = 0

    for sheet_row_num, row in data_rows:
        def _get(field: str) -> str:
            idx = col_map.get(field)
            if idx is None or idx >= len(row):
                return ""
            return row[idx].strip()

        raw_category = _get("category")
        title = _get("title")
        location = _get("location")
        highlight = _get("highlight")
        date_raw = _get("date_raw")
        source_raw = _get("source_raw")

        if not title and not highlight:
            continue

        date_info = parse_activity_date(date_raw, today)
        if date_info["is_expired"]:
            expired_count += 1
            continue

        primary_category, categories = extract_categories(raw_category)
        mrt_stations = extract_mrt_stations(location)

        source_col_idx = col_map.get("source_raw", -1)
        title_col_idx = col_map.get("title", -1)
        fallback_link = (
            hyperlinks.get((sheet_row_num, source_col_idx), "")
            or hyperlinks.get((sheet_row_num, title_col_idx), "")
        )
        source_url, source_label = parse_source_field(source_raw, fallback_hyperlink=fallback_link)

        stable_key = f"{raw_category}|{title}|{location}|{date_raw}"
        deal_id = hashlib.sha1(stable_key.encode("utf-8")).hexdigest()[:10]

        active_deals.append(
            {
                "id": deal_id,
                "row_number": sheet_row_num,
                "category": primary_category,
                "categories": categories,
                "raw_category": raw_category or primary_category,
                "title": title or "未命名活動",
                "location": location,
                "mrt_stations": [s["name"] for s in mrt_stations],
                "mrt_details": mrt_stations,
                "highlight": highlight,
                "date_raw": date_raw or "詳見官方公告",
                "status": date_info["status"],
                "start_date": date_info["start_date"],
                "end_date": date_info["end_date"],
                "is_upcoming": date_info["is_upcoming"],
                "days_until_start": date_info["days_until_start"],
                "upcoming_badge": date_info["upcoming_badge"],
                "days_remaining": date_info["days_remaining"],
                "is_expiring_soon": date_info["is_expiring_soon"],
                "expiry_badge": date_info["expiry_badge"],
                "source_url": source_url,
                "source_label": source_label,
                "source_raw": source_raw,
            }
        )

    # 最新收錄的情報排在最上方（依試算表列號由新到舊排序，使用者一眼看到最新情報）
    active_deals.sort(key=lambda d: d["row_number"], reverse=True)

    expiring_soon_count = sum(1 for d in active_deals if d["is_expiring_soon"])
    upcoming_count = sum(1 for d in active_deals if d["is_upcoming"])
    ongoing_count = len(active_deals) - expiring_soon_count - upcoming_count

    return {
        "updated_at": now_taipei.isoformat(timespec="seconds"),
        "updated_at_display": now_taipei.strftime("%Y/%m/%d %H:%M"),
        "timezone": "Asia/Taipei",
        "sheet_id": SHEET_ID,
        "stats": {
            "total_active": len(active_deals),
            "ongoing": ongoing_count,
            "expiring_soon": expiring_soon_count,
            "upcoming": upcoming_count,
            "filtered_expired": expired_count,
        },
        "deals": active_deals,
    }


def has_meaningful_changes(old_payload: Optional[dict[str, Any]], new_payload: dict[str, Any]) -> bool:
    """比對新舊 deals 資料是否有實質變動（避免無變動時產生多餘 git commit）。"""
    if not old_payload:
        return True
    return old_payload.get("deals") != new_payload.get("deals") or old_payload.get("stats") != new_payload.get("stats")


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取雙北新店與優惠 Google 試算表並輸出 data/deals.json")
    parser.add_argument(
        "--csv-file",
        type=Path,
        default=None,
        help="選填：從本地 CSV 檔案讀取（供離線測試），預設直接抓取公開 Google 試算表。",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="輸出 JSON 檔案路徑（預設：data/deals.json）",
    )
    parser.add_argument(
        "--force-timestamp",
        action="store_true",
        help="即使活動列表未變動，仍強制更新 updated_at 時間戳。",
    )
    args = parser.parse_args()

    now_taipei = datetime.now(TAIPEI_TZ)

    cell_hyperlinks: dict[tuple[int, int], str] = {}
    if args.csv_file:
        csv_text = args.csv_file.read_text(encoding="utf-8-sig")
    else:
        env_url = os.environ.get("SHEET_CSV_URL", "").strip()
        urls = [env_url] if env_url else DEFAULT_CSV_URLS
        csv_text = fetch_csv_text(urls)
        xlsx_url = os.environ.get("SHEET_XLSX_URL", DEFAULT_XLSX_URL).strip()
        if xlsx_url:
            cell_hyperlinks = fetch_xlsx_hyperlinks(xlsx_url)

    payload = process_csv_to_deals(csv_text, now_taipei, cell_hyperlinks=cell_hyperlinks)

    output_path: Path = args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)

    old_payload: Optional[dict[str, Any]] = None
    if output_path.exists():
        try:
            old_payload = json.loads(output_path.read_text(encoding="utf-8"))
        except Exception:
            old_payload = None

    if not args.force_timestamp and old_payload and not has_meaningful_changes(old_payload, payload):
        print(
            f"[fetch_deals] 資料無變動（有效活動 {payload['stats']['total_active']} 筆，"
            f"過濾已過期 {payload['stats']['filtered_expired']} 筆）。保留現有 {output_path}。"
        )
        return 0

    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"[fetch_deals] 成功輸出 {output_path}！"
        f"收錄總數：{payload['stats']['total_active']} 筆"
        f"（進行中 {payload['stats']['ongoing']}｜"
        f"即將到期 {payload['stats']['expiring_soon']}｜"
        f"搶先預告 {payload['stats']['upcoming']}）｜"
        f"已過濾過期：{payload['stats']['filtered_expired']} 筆｜"
        f"超連結擷取：{sum(1 for d in payload['deals'] if d['source_url'])} 筆｜"
        f"更新時間：{payload['updated_at_display']} (Asia/Taipei)"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except PermissionError as exc:
        print(f"\n[權限錯誤] {exc}\n", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:
        print(f"\n[執行錯誤] {exc}\n", file=sys.stderr)
        sys.exit(1)
