#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
24시간 실시간 트렌드 자동 블로그 & 쿠팡 파트너스 연동 봇 (GitHub Actions + GitHub Pages)
- 1단계(승인 전): 쿠팡 파트너스 다이나믹 배너 자동 삽입 (실적 15만 원 달성용)
- 2단계(승인 후): 쿠팡 파트너스 Open API 키 입력 시 실시간 키워드 맞춤 상품 카드 자동 생성
- 무단 크롤링 없음: 공식 Google Trends RSS + 공식 Gemini API + 공식 Coupang Partners API만 사용
"""

import argparse
import hashlib
import hmac
import html
import json
import os
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

# 경로 설정
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DOCS_DIR = ROOT_DIR / "docs"
POSTS_DIR = DOCS_DIR / "posts"
POSTS_JSON = DATA_DIR / "posts.json"
CUSTOM_KEYWORDS_FILE = DATA_DIR / "custom_keywords.txt"

KST = timezone(timedelta(hours=9))
DISCLOSURE_TEXT = (
    "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."
)

# 트렌드에 쇼핑 적합 키워드가 없을 때 사용하는 계절·생활 백업 키워드
FALLBACK_SHOPPING_TOPICS = [
    ("겨울 실내 건조 관리", "가습기 통세척", "생활·가전"),
    ("출퇴근 보온 텀블러", "대용량 보온 텀블러", "주방·리빙"),
    ("겨울철 난방비 절약 방법", "난방텐트 문풍지", "생활·가전"),
    ("재택근무 목 어깨 관리", "노트북 거치대 인체공학 마우스", "디지털·오피스"),
    ("자취방 공간 정리 수납 팁", "틈새 수납장 압축팩", "주방·리빙"),
    ("겨울 차량 실내 관리", "차량용 온열 방석 성에제거제", "자동차·아웃도어"),
    ("미세먼지 대비 실내 공기 관리", "공기청정기 필터 KF94 마스크", "생활·가전"),
    ("홈카페 입문 필수 준비물", "캡슐 커피머신 전동 거품기", "주방·리빙"),
    ("여행 캐리어 짐 싸기 노하우", "기내용 캐리어 여행용 압축 파우치", "여행·레저"),
    ("스마트폰 고속 충전기 선택 기준", "GaN PD 고속충전기 멀티탭", "디지털·오피스"),
]


def env_str(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


def load_posts() -> list:
    if not POSTS_JSON.exists():
        return []
    try:
        data = json.loads(POSTS_JSON.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as exc:
        print(f"[경고] posts.json 읽기 실패: {exc}")
        return []


def save_posts(posts: list) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    POSTS_JSON.write_text(
        json.dumps(posts, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def pop_custom_keyword() -> str:
    """data/custom_keywords.txt에 사용자가 적어둔 키워드가 있으면 첫 줄을 꺼내 사용"""
    if not CUSTOM_KEYWORDS_FILE.exists():
        return ""
    lines = CUSTOM_KEYWORDS_FILE.read_text(encoding="utf-8").splitlines()
    picked = ""
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if not picked and stripped and not stripped.startswith("#"):
            picked = stripped
            new_lines.append(f"# [완료] {stripped}")
        else:
            new_lines.append(line)
    if picked:
        CUSTOM_KEYWORDS_FILE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return picked


# =============================================================================
# 1. 실시간 구글 트렌드(한국) RSS 수집
# =============================================================================
def fetch_google_trends_kr(limit: int = 20) -> list:
    url = "https://trends.google.com/trending/rss?geo=KR"
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; AutoBlogBot/1.0)",
        "Accept-Language": "ko-KR,ko;q=0.9",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        trends = []
        for item in root.findall(".//item"):
            title_el = item.find("title")
            if title_el is None or not (title_el.text or "").strip():
                continue
            kw = title_el.text.strip()
            news_titles = []
            for child in item:
                if child.tag.endswith("news_item"):
                    for sub in child:
                        if sub.tag.endswith("news_item_title") and sub.text:
                            news_titles.append(sub.text.strip())
            trends.append({
                "keyword": kw,
                "context": " / ".join(news_titles[:2]),
            })
            if len(trends) >= limit:
                break
        print(f"[트렌드] 구글 트렌드 한국 실시간 키워드 {len(trends)}개 수집 완료")
        return trends
    except Exception as exc:
        print(f"[경고] 구글 트렌드 수집 실패 (백업 키워드로 전환): {exc}")
        return []


# =============================================================================
# 2. Gemini API 호출 (JSON 응답 강제)
# =============================================================================
def call_gemini_json(api_key: str, model: str, prompt: str, schema: dict) -> dict:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "responseMimeType": "application/json",
            "responseSchema": schema,
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=60)
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API 오류 ({resp.status_code}): {resp.text[:200]}")
    data = resp.json()
    text = data.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
    if not text:
        raise RuntimeError("Gemini API 응답 텍스트가 비어 있습니다.")
    return json.loads(text)


def select_best_topic(api_key: str, model: str, trends: list, used_keywords: set) -> dict:
    """실시간 트렌드 중 정치·사건사고·중복을 제외하고 쿠팡 쇼핑 연결에 적합한 주제 1개 선정"""
    candidates = [t for t in trends if t["keyword"].lower() not in used_keywords]

    if candidates:
        cand_text = "\n".join(
            f"- {c['keyword']}" + (f" (관련 뉴스: {c['context']})" if c["context"] else "")
            for c in candidates[:18]
        )
        prompt = f"""
당신은 한국 수익형 정보 블로그 및 쿠팡 파트너스 전문 편집장입니다.
아래 실시간 한국 트렌드 키워드 목록을 보고, **블로그 정보성 글 + 쿠팡 생활/가전/식품/취미/계절 상품 추천**으로 자연스럽게 연결할 수 있는 키워드 1개를 고르세요.

[절대 선택 금지 주제]
- 정치, 선거, 정당, 외교 갈등
- 범죄, 사건사고, 사망, 재난 인명피해, 논란·스캔들
- 도박, 성인, 불법, 의약품 효능 과장 우려 주제
- 스포츠 경기 단순 승패나 연예인 사생활 가십처럼 쇼핑 상품과 전혀 무관한 주제

[선호 주제]
- 날씨·계절 변화(한파, 폭염, 장마, 미세먼지, 환절기)
- 신제품·IT 기기·가전·생활용품·식품·건강관리·여행·캠핑·운동·반려동물·선물·인테리어

[실시간 후보 목록]
{cand_text}

[이미 작성한 키워드 (중복 금지)]
{', '.join(list(used_keywords)[-30:]) or '없음'}

만약 목록에 쇼핑/생활 정보로 연결하기 적절한 키워드가 **단 하나도 없다면** `found_suitable`을 false로 반환하세요.
적절한 키워드가 있다면 `found_suitable`을 true로 하고, 쿠팡에서 실제로 상품 검색이 잘 되는 2~3단어 검색어(`coupang_keyword`)를 함께 제시하세요.
""".strip()

        schema = {
            "type": "OBJECT",
            "properties": {
                "found_suitable": {"type": "BOOLEAN"},
                "selected_trend": {"type": "STRING"},
                "coupang_keyword": {"type": "STRING"},
                "category": {"type": "STRING"},
                "angle": {"type": "STRING"},
            },
            "required": ["found_suitable", "selected_trend", "coupang_keyword", "category", "angle"],
        }
        try:
            res = call_gemini_json(api_key, model, prompt, schema)
            if res.get("found_suitable") and res.get("selected_trend"):
                print(f"[AI 필터] 트렌드 선정 성공: {res['selected_trend']} -> 쿠팡 검색어: {res['coupang_keyword']}")
                return res
            print("[AI 필터] 실시간 트렌드 중 쇼핑 적합 키워드 없음 → 계절·생활 백업 주제로 전환")
        except Exception as exc:
            print(f"[경고] AI 트렌드 선별 중 오류 (백업 주제 사용): {exc}")

    # 백업 쇼핑 주제 중 아직 안 쓴 항목 선택
    for topic, c_kw, cat in FALLBACK_SHOPPING_TOPICS:
        if topic.lower() not in used_keywords and c_kw.lower() not in used_keywords:
            return {
                "found_suitable": True,
                "selected_trend": topic,
                "coupang_keyword": c_kw,
                "category": cat,
                "angle": f"{topic} 관련 실용 정보와 구매 전 체크리스트 정리",
            }

    # 모두 소진 시 오늘 날짜 기준 시즌 주제로 순환
    idx = datetime.now(KST).timetuple().tm_yday % len(FALLBACK_SHOPPING_TOPICS)
    topic, c_kw, cat = FALLBACK_SHOPPING_TOPICS[idx]
    today_label = datetime.now(KST).strftime("%Y년 %m월")
    return {
        "found_suitable": True,
        "selected_trend": f"{today_label} {topic}",
        "coupang_keyword": c_kw,
        "category": cat,
        "angle": f"{today_label} 최신 기준 {topic} 핵심 가이드",
    }


# =============================================================================
# 3. 쿠팡 파트너스 공식 API 연동 (최종 승인 후 키 입력 시 자동 활성화)
# =============================================================================
def generate_coupang_hmac(method: str, url_path: str, secret_key: str, access_key: str) -> str:
    path, *query_parts = url_path.split("?", 1)
    query = query_parts[0] if query_parts else ""
    datetime_gmt = datetime.now(timezone.utc).strftime("%y%m%dT%H%M%SZ")
    message = datetime_gmt + method + path + query
    signature = hmac.new(
        secret_key.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"CEA algorithm=HmacSHA256, access-key={access_key}, signed-date={datetime_gmt}, signature={signature}"


def search_coupang_products(keyword: str, access_key: str, secret_key: str, sub_id: str = "", limit: int = 3) -> list:
    if not access_key or not secret_key:
        return []
    encoded_kw = urllib.parse.quote(keyword)
    url_path = f"/v2/providers/affiliate_open_api/apis/openapi/v1/products/search?keyword={encoded_kw}&limit={limit}"
    if sub_id:
        url_path += f"&subId={urllib.parse.quote(sub_id)}"

    auth_header = generate_coupang_hmac("GET", url_path, secret_key, access_key)
    full_url = f"https://api-gateway.coupang.com{url_path}"
    headers = {
        "Authorization": auth_header,
        "Content-Type": "application/json;charset=UTF-8",
    }
    try:
        resp = requests.get(full_url, headers=headers, timeout=15)
        if resp.status_code != 200:
            print(f"[경고] 쿠팡 API 응답 오류 ({resp.status_code}): {resp.text[:160]}")
            return []
        payload = resp.json()
        raw_items = payload.get("data", {}).get("productData", []) or []
        products = []
        for item in raw_items[:limit]:
            products.append({
                "name": str(item.get("productName", "")).strip(),
                "price": int(item.get("productPrice", 0) or 0),
                "image": str(item.get("productImage", "")).strip(),
                "url": str(item.get("productUrl", "")).strip(),
                "is_rocket": bool(item.get("isRocket", False)),
                "is_free_shipping": bool(item.get("isFreeShipping", False)),
            })
        print(f"[쿠팡 API] '{keyword}' 관련 상품 {len(products)}개 조회 성공")
        return products
    except Exception as exc:
        print(f"[경고] 쿠팡 API 호출 실패: {exc}")
        return []


# =============================================================================
# 4. AI 블로그 본문 작성 (SEO + 과대광고 방지)
# =============================================================================
def generate_blog_article(api_key: str, model: str, topic: dict, products: list) -> dict:
    product_context = ""
    if products:
        lines = [
            f"- {p['name']} (가격: {p['price']:,}원, {'로켓배송' if p['is_rocket'] else '일반배송'})"
            for p in products
        ]
        product_context = "\n[함께 소개할 쿠팡 상품 목록 (가격 변동 가능성 안내 포함)]\n" + "\n".join(lines)

    prompt = f"""
당신은 한국어 검색 최적화(SEO) 정보 블로그 전문 작가입니다.
아래 주제로 독자에게 실제로 도움이 되는 깔끔하고 신뢰감 있는 한국어 블로그 포스팅을 작성하세요.

[주제 정보]
- 트렌드/주제: {topic['selected_trend']}
- 핵심 관점: {topic['angle']}
- 연관 쇼핑 키워드: {topic['coupang_keyword']}
- 카테고리: {topic['category']}
{product_context}

[작성 규칙 — 반드시 준수]
1. 제목(`title`): 클릭하고 싶으면서도 과장되지 않은 자연스러운 한국어 SEO 제목 (30~48자).
2. 요약(`meta_description`): 검색 결과 미리보기용 핵심 요약 (90~140자).
3. 본문(`body_html`):
   - `<h2>`, `<h3>`, `<p>`, `<ul>`, `<ol>`, `<li>`, `<strong>` 태그만 사용해 깔끔한 HTML 본문 작성 (전체 1,400~2,000자 분량).
   - `<html>`, `<body>`, `<h1>`, `<script>`, `<style>` 태그는 절대 넣지 마세요.
   - 구성: ① 왜 지금 이 주제가 주목받는지 도입부 → ② 핵심 실용 정보·활용 팁 2~3섹션 → ③ 관련 제품 고를 때 체크리스트 3~4가지 → ④ 자주 묻는 질문(FAQ) 2개.
   - 의료·질병 치료/완치/특효 같은 과대광고나 근거 없는 최상급("무조건 1위", "100% 보장") 표현은 절대 사용하지 마세요.
   - 쿠팡 대가성 문구는 시스템이 상단에 자동 삽입하므로 본문에 중복해 쓰지 마세요.
4. 태그(`tags`): 검색 유입에 도움이 되는 연관 태그 5~7개 배열.
""".strip()

    schema = {
        "type": "OBJECT",
        "properties": {
            "title": {"type": "STRING"},
            "meta_description": {"type": "STRING"},
            "category": {"type": "STRING"},
            "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
            "body_html": {"type": "STRING"},
        },
        "required": ["title", "meta_description", "category", "tags", "body_html"],
    }
    return call_gemini_json(api_key, model, prompt, schema)


# =============================================================================
# 5. 정적 블로그 HTML / 사이트맵 / robots.txt 자동 생성 (GitHub Pages용)
# =============================================================================
SHARED_CSS = """
:root {
  --bg: #f6f7fb;
  --card: #ffffff;
  --primary: #1d4ed8;
  --primary-dark: #1e3a8a;
  --text: #1e293b;
  --muted: #64748b;
  --border: #e2e8f0;
  --accent-bg: #eff6ff;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: 'Pretendard', 'Apple SD Gothic Neo', 'Malgun Gothic', -apple-system, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.75;
}
a { color: inherit; text-decoration: none; }
header.site-header {
  background: #0f172a;
  color: #fff;
  padding: 20px;
  border-bottom: 1px solid rgba(255,255,255,0.08);
}
.header-inner {
  max-width: 960px;
  margin: 0 auto;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.site-title { font-size: 20px; font-weight: 800; letter-spacing: -0.02em; }
.site-sub { font-size: 13px; color: #cbd5e1; margin-top: 2px; }
.nav-link {
  font-size: 13.5px;
  font-weight: 600;
  padding: 7px 13px;
  border-radius: 8px;
  background: rgba(255,255,255,0.12);
}
.nav-link:hover { background: rgba(255,255,255,0.2); }
.container {
  max-width: 960px;
  margin: 26px auto 60px;
  padding: 0 18px;
}
.search-bar {
  display: flex;
  gap: 8px;
  margin-bottom: 18px;
  flex-wrap: wrap;
}
.search-input {
  flex: 1;
  min-width: 220px;
  padding: 11px 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
  font-size: 14px;
  background: #fff;
}
.post-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 16px;
}
.post-card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  transition: transform 0.15s ease, box-shadow 0.15s ease;
}
.post-card:hover {
  transform: translateY(-2px);
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.08);
}
.cat-badge {
  display: inline-block;
  font-size: 11.5px;
  font-weight: 700;
  color: var(--primary);
  background: var(--accent-bg);
  padding: 3px 9px;
  border-radius: 999px;
  margin-bottom: 10px;
}
.card-title { font-size: 17px; font-weight: 700; line-height: 1.45; margin-bottom: 8px; color: #0f172a; }
.card-desc { font-size: 13.5px; color: var(--muted); margin-bottom: 14px; line-height: 1.55; }
.card-meta { font-size: 12px; color: #94a3b8; display: flex; justify-content: space-between; }

/* Article Page */
article.post-box {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 32px 28px;
  box-shadow: 0 4px 16px rgba(15, 23, 42, 0.04);
}
@media (max-width: 640px) {
  article.post-box { padding: 22px 18px; }
}
.disclosure-box {
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-left: 4px solid var(--primary);
  border-radius: 8px;
  padding: 11px 14px;
  font-size: 12.5px;
  color: #475569;
  margin-bottom: 20px;
}
article h1 { font-size: 26px; font-weight: 800; line-height: 1.38; margin-bottom: 10px; color: #0f172a; }
.post-meta { font-size: 13px; color: var(--muted); margin-bottom: 24px; padding-bottom: 16px; border-bottom: 1px solid var(--border); }
.post-body h2 { font-size: 20px; font-weight: 700; margin: 28px 0 10px; color: #0f172a; }
.post-body h3 { font-size: 17px; font-weight: 700; margin: 20px 0 8px; color: #1e293b; }
.post-body p { margin-bottom: 14px; font-size: 15.5px; }
.post-body ul, .post-body ol { padding-left: 22px; margin-bottom: 16px; font-size: 15px; }
.post-body li { margin-bottom: 7px; }

/* Coupang Product Cards */
.coupang-section {
  margin: 30px 0;
  padding: 20px;
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 14px;
}
.coupang-section-title {
  font-size: 17px;
  font-weight: 800;
  margin-bottom: 14px;
  color: #0f172a;
}
.product-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 14px;
}
.product-card {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}
.product-card img {
  width: 100%;
  height: 180px;
  object-fit: contain;
  border-radius: 8px;
  background: #fff;
  margin-bottom: 10px;
}
.product-name { font-size: 13.5px; font-weight: 600; line-height: 1.45; margin-bottom: 8px; color: #1e293b; }
.product-price { font-size: 16px; font-weight: 800; color: #dc2626; margin-bottom: 10px; }
.rocket-badge {
  display: inline-block;
  font-size: 11px;
  font-weight: 700;
  color: #0369a1;
  background: #e0f2fe;
  padding: 2px 7px;
  border-radius: 4px;
  margin-left: 6px;
}
.buy-btn {
  display: block;
  text-align: center;
  background: #2563eb;
  color: #fff !important;
  font-size: 13.5px;
  font-weight: 700;
  padding: 10px;
  border-radius: 8px;
}
.buy-btn:hover { background: #1d4ed8; }
.banner-wrap {
  margin: 26px 0;
  text-align: center;
  overflow-x: auto;
}
.tags-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 26px;
  padding-top: 18px;
  border-top: 1px solid var(--border);
}
.tag-chip {
  font-size: 12.5px;
  background: #f1f5f9;
  color: #475569;
  padding: 4px 10px;
  border-radius: 6px;
}
footer.site-footer {
  text-align: center;
  font-size: 12.5px;
  color: #94a3b8;
  padding: 24px 16px;
  border-top: 1px solid var(--border);
  margin-top: 40px;
}
"""


def build_coupang_block(post: dict, dynamic_banner_html: str) -> str:
    products = post.get("products") or []
    if products:
        cards = []
        for p in products:
            rocket = '<span class="rocket-badge">로켓배송</span>' if p.get("is_rocket") else ""
            price_str = f"{int(p.get('price', 0)):,}원" if p.get("price") else "쿠팡에서 가격 확인"
            img_html = f'<img src="{html.escape(p["image"])}" alt="{html.escape(p["name"])}" loading="lazy" />' if p.get("image") else ""
            cards.append(f"""
            <div class="product-card">
              <div>
                {img_html}
                <div class="product-name">{html.escape(p.get("name", ""))}</div>
              </div>
              <div>
                <div class="product-price">{price_str}{rocket}</div>
                <a class="buy-btn" href="{html.escape(p.get("url", "#"))}" target="_blank" rel="noopener noreferrer sponsored">최저가·리뷰 확인하기 →</a>
              </div>
            </div>
            """)
        return f"""
        <section class="coupang-section">
          <div class="coupang-section-title">🛒 관련 인기 상품 한눈에 보기</div>
          <div class="product-grid">{''.join(cards)}</div>
          <p style="font-size:12px; color:#64748b; margin-top:12px;">※ 표시된 가격은 작성 시점 기준이며 쿠팡 판매 상황에 따라 변동될 수 있습니다.</p>
        </section>
        """

    if dynamic_banner_html:
        return f"""
        <section class="coupang-section">
          <div class="coupang-section-title">🛒 오늘의 추천 쇼핑 아이템</div>
          <div class="banner-wrap">{dynamic_banner_html}</div>
        </section>
        """

    return ""


def render_post_page(post: dict, blog_title: str, dynamic_banner_html: str) -> str:
    title = html.escape(post["title"])
    desc = html.escape(post.get("meta_description", ""))
    cat = html.escape(post.get("category", "트렌드"))
    created_at = html.escape(post.get("created_at", ""))
    tags_html = "".join(
        f'<span class="tag-chip">#{html.escape(t)}</span>'
        for t in (post.get("tags") or [])
    )
    coupang_block = build_coupang_block(post, dynamic_banner_html)
    # 쿠팡 링크·배너가 있을 때와 모든 수익화 글 상단에 법적 대가성 문구 표기
    disclosure_html = f'<div class="disclosure-box">{html.escape(DISCLOSURE_TEXT)}</div>'

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title} | {html.escape(blog_title)}</title>
  <meta name="description" content="{desc}" />
  <meta property="og:title" content="{title}" />
  <meta property="og:description" content="{desc}" />
  <meta property="og:type" content="article" />
  <style>{SHARED_CSS}</style>
</head>
<body>
  <header class="site-header">
    <div class="header-inner">
      <div>
        <a href="../index.html" class="site-title">{html.escape(blog_title)}</a>
        <div class="site-sub">매일 업데이트되는 실시간 생활 트렌드 &amp; 쇼핑 가이드</div>
      </div>
      <a href="../index.html" class="nav-link">← 전체 글 목록</a>
    </div>
  </header>

  <main class="container">
    <article class="post-box">
      {disclosure_html}
      <span class="cat-badge">{cat}</span>
      <h1>{title}</h1>
      <div class="post-meta">작성일: {created_at} · 키워드: {html.escape(post.get('trend_keyword', ''))}</div>

      <div class="post-body">
        {post.get('body_html', '')}
      </div>

      {coupang_block}

      <div class="tags-wrap">{tags_html}</div>
    </article>
  </main>

  <footer class="site-footer">
    © {datetime.now(KST).year} {html.escape(blog_title)} · {html.escape(DISCLOSURE_TEXT)}
  </footer>
</body>
</html>
"""


def render_index_page(posts: list, blog_title: str, dynamic_banner_html: str) -> str:
    cards = []
    for p in posts:
        cards.append(f"""
        <a class="post-card" href="posts/{html.escape(p['slug'])}.html" data-search="{html.escape((p['title'] + ' ' + p.get('category', '') + ' ' + ' '.join(p.get('tags', []))).lower())}">
          <div>
            <span class="cat-badge">{html.escape(p.get('category', '트렌드'))}</span>
            <div class="card-title">{html.escape(p['title'])}</div>
            <div class="card-desc">{html.escape(p.get('meta_description', ''))}</div>
          </div>
          <div class="card-meta">
            <span>{html.escape(p.get('created_at', ''))}</span>
            <span style="color:#2563eb; font-weight:700;">읽어보기 →</span>
          </div>
        </a>
        """)

    banner_section = (
        f'<div class="banner-wrap" style="margin:0 0 22px;">{dynamic_banner_html}</div>'
        if dynamic_banner_html
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(blog_title)}</title>
  <meta name="description" content="실시간 트렌드 기반 생활 정보와 실용 쇼핑 가이드를 매일 자동으로 정리합니다." />
  <style>{SHARED_CSS}</style>
</head>
<body>
  <header class="site-header">
    <div class="header-inner">
      <div>
        <div class="site-title">{html.escape(blog_title)}</div>
        <div class="site-sub">실시간 트렌드 기반 생활 정보 &amp; 똑똑한 쇼핑 가이드</div>
      </div>
      <div style="font-size:12.5px; color:#94a3b8;">총 {len(posts)}개의 가이드</div>
    </div>
  </header>

  <main class="container">
    <div class="disclosure-box">{html.escape(DISCLOSURE_TEXT)}</div>
    {banner_section}
    <div class="search-bar">
      <input type="text" id="searchInput" class="search-input" placeholder="🔍 관심 있는 키워드나 카테고리를 검색해 보세요..." oninput="filterPosts()" />
    </div>
    <section class="post-grid" id="postGrid">
      {''.join(cards)}
    </section>
  </main>

  <footer class="site-footer">
    © {datetime.now(KST).year} {html.escape(blog_title)}
  </footer>

  <script>
    function filterPosts() {{
      const q = (document.getElementById('searchInput').value || '').trim().toLowerCase();
      document.querySelectorAll('#postGrid .post-card').forEach(card => {{
        const hay = card.getAttribute('data-search') || '';
        card.style.display = (!q || hay.includes(q)) ? 'flex' : 'none';
      }});
    }}
  </script>
</body>
</html>
"""


def rebuild_site(posts: list, blog_title: str, blog_url: str, dynamic_banner_html: str) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    POSTS_DIR.mkdir(parents=True, exist_ok=True)

    # 개별 포스트 HTML 생성
    for post in posts:
        post_html = render_post_page(post, blog_title, dynamic_banner_html)
        (POSTS_DIR / f"{post['slug']}.html").write_text(post_html, encoding="utf-8")

    # 메인 index.html 생성
    index_html = render_index_page(posts, blog_title, dynamic_banner_html)
    (DOCS_DIR / "index.html").write_text(index_html, encoding="utf-8")

    # sitemap.xml & robots.txt 생성 (구글·네이버 검색 노출용)
    clean_base = blog_url.rstrip("/")
    if clean_base:
        urls = [f"  <url><loc>{html.escape(clean_base)}/</loc></url>"]
        for p in posts:
            urls.append(f"  <url><loc>{html.escape(clean_base)}/posts/{html.escape(p['slug'])}.html</loc></url>")
        sitemap = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(urls)
            + "\n</urlset>\n"
        )
        (DOCS_DIR / "sitemap.xml").write_text(sitemap, encoding="utf-8")
        (DOCS_DIR / "robots.txt").write_text(
            f"User-agent: *\nAllow: /\nSitemap: {clean_base}/sitemap.xml\n",
            encoding="utf-8",
        )
    else:
        (DOCS_DIR / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")

    print(f"[빌드 완료] 총 {len(posts)}개 글 + index.html + sitemap 생성 완료")


def make_slug(now_kst: datetime, keyword: str) -> str:
    date_part = now_kst.strftime("%Y%m%d-%H%M")
    short_hash = hashlib.md5(f"{date_part}-{keyword}".encode("utf-8")).hexdigest()[:6]
    return f"{date_part}-{short_hash}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild-only", action="store_true", help="새 글을 쓰지 않고 기존 posts.json으로 HTML만 다시 빌드")
    args = parser.parse_args()

    blog_title = env_str("BLOG_TITLE", "오늘의 트렌드 쇼핑 노트")
    blog_url = env_str("BLOG_URL", "")
    dynamic_banner = env_str("COUPANG_DYNAMIC_BANNER", "")
    posts = load_posts()

    if args.rebuild_only:
        rebuild_site(posts, blog_title, blog_url, dynamic_banner)
        return

    api_key = env_str("GEMINI_API_KEY", "")
    if not api_key:
        print("[오류] GEMINI_API_KEY 시크릿이 설정되지 않았습니다.")
        print("깃허브 저장소 [Settings -> Secrets and variables -> Actions]에 GEMINI_API_KEY를 등록해 주세요.")
        sys.exit(1)

    model = env_str("GEMINI_MODEL", "gemini-2.5-flash")
    cp_access = env_str("COUPANG_ACCESS_KEY", "")
    cp_secret = env_str("COUPANG_SECRET_KEY", "")
    cp_sub_id = env_str("COUPANG_SUB_ID", "")

    used_keywords = set()
    for p in posts:
        if p.get("trend_keyword"):
            used_keywords.add(p["trend_keyword"].lower())
        if p.get("coupang_keyword"):
            used_keywords.add(p["coupang_keyword"].lower())

    # 1) 사용자 지정 키워드가 있으면 우선 사용, 없으면 실시간 구글 트렌드 수집
    custom_kw = pop_custom_keyword()
    if custom_kw:
        print(f"[사용자 지정 키워드] '{custom_kw}' 로 글을 작성합니다.")
        topic = {
            "found_suitable": True,
            "selected_trend": custom_kw,
            "coupang_keyword": custom_kw,
            "category": "추천 가이드",
            "angle": f"{custom_kw} 핵심 비교 및 구매 전 체크리스트",
        }
    else:
        trends = fetch_google_trends_kr(limit=20)
        topic = select_best_topic(api_key, model, trends, used_keywords)

    # 2) 쿠팡 파트너스 연동 (승인 후 API 키 있으면 상품 검색, 승인 전이면 다이나믹 배너 모드)
    products = []
    coupang_mode = "dynamic_banner" if dynamic_banner else "text_only"
    if cp_access and cp_secret:
        products = search_coupang_products(
            topic["coupang_keyword"],
            access_key=cp_access,
            secret_key=cp_secret,
            sub_id=cp_sub_id,
            limit=3,
        )
        if products:
            coupang_mode = "api_products"

    # 3) Gemini AI 글 생성
    print(f"[AI 작성 시작] 주제: {topic['selected_trend']} (모델: {model})")
    article = generate_blog_article(api_key, model, topic, products)

    now_kst = datetime.now(KST)
    slug = make_slug(now_kst, topic["selected_trend"])
    new_post = {
        "id": slug,
        "slug": slug,
        "title": article["title"].strip(),
        "meta_description": article["meta_description"].strip(),
        "category": article.get("category") or topic.get("category") or "트렌드",
        "trend_keyword": topic["selected_trend"],
        "coupang_keyword": topic["coupang_keyword"],
        "tags": article.get("tags") or [],
        "created_at": now_kst.strftime("%Y-%m-%d %H:%M"),
        "disclosure_included": True,
        "coupang_mode": coupang_mode,
        "products": products,
        "body_html": article["body_html"].strip(),
    }

    # 최신 글을 맨 앞에 추가 (최대 300개 유지)
    posts.insert(0, new_post)
    posts = posts[:300]
    save_posts(posts)

    # 4) 블로그 전체 HTML / 사이트맵 재빌드
    rebuild_site(posts, blog_title, blog_url, dynamic_banner)
    print(f"[발행 완료] 제목: {new_post['title']} | 쿠팡 모드: {coupang_mode}")


if __name__ == "__main__":
    main()
