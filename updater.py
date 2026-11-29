# -*- coding: utf-8 -*-
"""
매일 월~금 18:00 (장 마감 후) 네이버 금융 공식 종가 및 월별 분배금(배당금) 자동 수집,
매수단가 기준 목표 수익/손실률 도달 체크 후 대시보드(index.html) 안전 갱신 스크립트
"""
import json
import os
import re
import urllib.request
from datetime import datetime
import pytz

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}

def fetch_json(url):
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

def get_naver_close_price(code):
    """네이버 금융 공식 종가 조회"""
    clean_code = code.replace("A", "").strip()
    if clean_code in ["00001", "1051068"]:
        return 1.0
    if clean_code in ["1058298", "1058337"]:
        return None

    data = fetch_json(f"https://m.stock.naver.com/api/stock/{clean_code}/basic")
    if data:
        close_price_str = data.get("nowPrice") or data.get("closePrice")
        if close_price_str:
            return float(str(close_price_str).replace(",", ""))
    return None

def get_naver_etf_monthly_dividends(code, target_year=2026):
    """
    네이버 금융 ETF/주식 분배금(배당금) API에서 해당 연도 월별(1~12월) 주당 배당금 단가(원) 조회
    반환 예: {10: 125.0, 11: 130.0}
    """
    clean_code = code.replace("A", "").strip()
    if clean_code in ["00001", "1051068", "1058298", "1058337"] or len(clean_code) != 6:
        return {}

    monthly_dps = {}
    endpoints = [
        f"https://m.stock.naver.com/api/etf/{clean_code}/dividend?page=1&pageSize=24",
        f"https://m.stock.naver.com/api/stock/{clean_code}/dividend?page=1&pageSize=24"
    ]

    for url in endpoints:
        data = fetch_json(url)
        if not data:
            continue

        items = []
        if isinstance(data, dict):
            res = data.get("result")
            if isinstance(res, dict):
                items = res.get("dividendList") or res.get("items") or []
            if not items:
                items = data.get("dividendList") or data.get("items") or []
        elif isinstance(data, list):
            items = data

        if not items:
            continue

        for item in items:
            date_str = str(
                item.get("paymentDate")
                or item.get("baseDate")
                or item.get("recordDate")
                or item.get("exDividendDate")
                or ""
            )
            dps_raw = (
                item.get("dividendAmount")
                or item.get("cashDividend")
                or item.get("amount")
                or item.get("dps")
                or 0
            )
            try:
                dps = float(str(dps_raw).replace(",", "").replace("원", "").strip())
            except ValueError:
                dps = 0.0

            if dps <= 0 or not date_str:
                continue

            m = re.search(r'(\d{4})[.-](\d{1,2})[.-](\d{1,2})', date_str)
            if m:
                y, month = int(m.group(1)), int(m.group(2))
                if y == target_year:
                    monthly_dps[month] = monthly_dps.get(month, 0.0) + dps

        if monthly_dps:
            break

    return monthly_dps

def send_alert_if_needed(alert_items):
    """목표 수익/손실 도달 종목 콘솔 리포트 (추후 텔레그램/이메일 확장 가능)"""
    if not alert_items:
        print("목표 수익/손실 도달 종목 없음.")
        return
    print("\n================ [매매 시그널 알림 발생] ================")
    for item in alert_items:
        print(f"• [{item['account']}] {item['name']} ({item['ticker']}) : {item['ret']:+.2f}% ({item['signal']})")
    print("=========================================================\n")

def extract_marked_json(html, start_marker, end_marker, var_name):
    """전용 마커 사이의 JSON 배열을 안전하게 추출"""
    pattern = rf'{re.escape(start_marker)}\s*const\s+{var_name}\s*=\s*(\[[\s\S]*?\]);\s*{re.escape(end_marker)}'
    m = re.search(pattern, html)
    if m:
        return json.loads(m.group(1)), True
    return None, False

def replace_marked_json(html, start_marker, end_marker, var_name, data_obj):
    """전용 마커 사이의 JSON 배열만 정확히 1회 안전 치환 (다른 JS 코드 훼손 원천 차단)"""
    pattern = rf'{re.escape(start_marker)}[\s\S]*?{re.escape(end_marker)}'
    json_str = json.dumps(data_obj, ensure_ascii=False, indent=2)
    replacement = f"{start_marker}\n  const {var_name} = {json_str};\n  {end_marker}"
    new_html, count = re.subn(pattern, lambda m: replacement, html, count=1)
    if count != 1:
        raise RuntimeError(f"마커 치환 실패: {start_marker} ~ {end_marker}")
    return new_html

def update_dashboard():
    target_file = "index.html"
    if not os.path.exists(target_file):
        target_file = "etf_portfolio_dashboard_final.html"

    with open(target_file, "r", encoding="utf-8") as f:
        html = f.read()

    # 1. 전용 마커 기반으로 데이터 안전 추출
    div_accounts, ok_div = extract_marked_json(
        html, "/* __START_DIV_MATRIX__ */", "/* __END_DIV_MATRIX__ */", "divMatrixAccounts"
    )
    holdings, ok_hold = extract_marked_json(
        html, "/* __START_HOLDINGS_DATA__ */", "/* __END_HOLDINGS_DATA__ */", "holdingsData"
    )

    if not ok_div or not ok_hold:
        print("오류: index.html에서 데이터 마커(__START_DIV_MATRIX__ / __START_HOLDINGS_DATA__)를 찾을 수 없습니다.")
        return

    print(f"총 {len(holdings)}개 종목 종가 및 10·11월 배당금 단가 수집 시작...")

    # 종목별 월별 배당금 단가 캐시
    div_cache = {}
    for t in set(h.get("ticker", "") for h in holdings):
        div_cache[t] = get_naver_etf_monthly_dividends(t, target_year=2026)

    covered_call_keywords = ['커버드콜', '타겟데일리', '위클리']
    total_eval = 0.0
    total_buy = 0.0
    covered_call_eval = 0.0
    alert_items = []

    # 2. 종목별 종가, 수익률, 목표 도달 여부 계산
    for h in holdings:
        ticker = h.get("ticker", "")
        qty = h.get("qty", 0)
        buy_total = h.get("buyTotal", 0.0)

        if "targetUp" not in h:
            h["targetUp"] = 15.0
        if "targetDown" not in h:
            h["targetDown"] = -15.0

        new_close = get_naver_close_price(ticker)
        if new_close is not None and qty > 0:
            h["evalTotal"] = round(new_close * qty, 1)
            h["diff"] = round(h["evalTotal"] - buy_total, 1)
            h["ret"] = round((h["diff"] / buy_total * 100), 2) if buy_total > 0 else 0.0

        eval_amt = h.get("evalTotal", 0.0)
        ret = h.get("ret", 0.0)
        total_eval += eval_amt
        total_buy += buy_total

        if any(k in h.get("name", "") for k in covered_call_keywords):
            covered_call_eval += eval_amt

        if ticker not in ["A00001", "1051068"] and qty > 0:
            if ret >= abs(h["targetUp"]):
                alert_items.append({
                    "account": h["account"], "name": h["name"], "ticker": ticker,
                    "ret": ret, "signal": f"목표수익(+{abs(h['targetUp'])}%) 도달"
                })
            elif ret <= -abs(h["targetDown"]):
                alert_items.append({
                    "account": h["account"], "name": h["name"], "ticker": ticker,
                    "ret": ret, "signal": f"손실한도(-{abs(h['targetDown'])}%) 도달"
                })

    send_alert_if_needed(alert_items)

    # 3. 10월(idx 9), 11월(idx 10) 배당금 단가 × 현재 보유 수량 자동 반영
    holdings_by_acc = {"연금 A 계좌": [], "연금 B 계좌": [], "ISA 계좌": [], "연금 DC 계좌": []}
    for h in holdings:
        if h["account"] in holdings_by_acc:
            holdings_by_acc[h["account"]].append(h)

    for acc_obj in div_accounts:
        acc_name = acc_obj["name"]
        acc_holdings = holdings_by_acc.get(acc_name, [])

        existing_etf_map = {}
        for e in acc_obj.get("etfs", []):
            m = re.search(r'\((A?\w+)\)', e["name"])
            if m:
                existing_etf_map[m.group(1)] = e

        updated_etfs = []
        acc_monthly = list(acc_obj.get("monthly", [0] * 12))
        oct_sum_from_etfs = 0
        nov_sum_from_etfs = 0

        for h in acc_holdings:
            t = h["ticker"]
            qty = h["qty"]
            if t in ["A00001", "1051068"] or qty <= 0:
                continue

            dps_map = div_cache.get(t, {})
            oct_dps = dps_map.get(10, 0.0)
            nov_dps = dps_map.get(11, 0.0)

            etf_entry = existing_etf_map.get(t)
            if not etf_entry:
                if oct_dps == 0 and nov_dps == 0:
                    continue
                etf_entry = {
                    "name": f"{h['name']} ({t})",
                    "principal": f"₩ {int(h['buyTotal']):,}",
                    "retNoDiv": f"{h['ret']:+.2f}%",
                    "divYield": "+0.00%",
                    "retCum": f"{h['ret']:+.2f}%",
                    "evalCum": f"₩ {int(h['evalTotal']):,}",
                    "buyCum": f"₩ {int(h['buyTotal']):,}",
                    "divTotal": "₩ 0",
                    "d24": "-",
                    "d25": "-",
                    "d26": "₩ 0",
                    "monthly": [0] * 12
                }

            # 수집된 단가가 있을 때만 현재 보유 수량 기준으로 자동 계산하여 갱신
            if oct_dps > 0:
                etf_entry["monthly"][9] = int(round(oct_dps * qty))
            if nov_dps > 0:
                etf_entry["monthly"][10] = int(round(nov_dps * qty))

            oct_sum_from_etfs += etf_entry["monthly"][9]
            nov_sum_from_etfs += etf_entry["monthly"][10]

            etf_entry["principal"] = f"₩ {int(h['buyTotal']):,}"
            etf_entry["evalCum"] = f"₩ {int(h['evalTotal']):,}"
            etf_entry["buyCum"] = f"₩ {int(h['buyTotal']):,}"
            etf_entry["retNoDiv"] = f"{h['ret']:+.2f}%"

            d26_val = sum(etf_entry["monthly"][:11])
            etf_entry["d26"] = f"₩ {d26_val:,}"

            d24_num = int(re.sub(r'[^0-9]', '', etf_entry.get("d24", "0")) or 0)
            d25_num = int(re.sub(r'[^0-9]', '', etf_entry.get("d25", "0")) or 0)
            div_tot_val = d24_num + d25_num + d26_val
            etf_entry["divTotal"] = f"₩ {div_tot_val:,}"

            div_yield = (div_tot_val / h["buyTotal"] * 100) if h["buyTotal"] > 0 else 0.0
            etf_entry["divYield"] = f"+{div_yield:.2f}%"
            etf_entry["retCum"] = f"{(h['ret'] + div_yield):+.2f}%"

            updated_etfs.append(etf_entry)

        acc_obj["etfs"] = updated_etfs
        if oct_sum_from_etfs > 0:
            acc_monthly[9] = oct_sum_from_etfs
        if nov_sum_from_etfs > 0:
            acc_monthly[10] = nov_sum_from_etfs
        acc_obj["monthly"] = acc_monthly

        acc_buy = sum(h["buyTotal"] for h in acc_holdings)
        acc_eval = sum(h["evalTotal"] for h in acc_holdings)
        acc_no_div_ret = ((acc_eval - acc_buy) / acc_buy * 100) if acc_buy > 0 else 0.0
        acc_d26 = sum(acc_monthly[:11])
        acc_d24 = int(re.sub(r'[^0-9]', '', acc_obj.get("d24", "0")) or 0)
        acc_d25 = int(re.sub(r'[^0-9]', '', acc_obj.get("d25", "0")) or 0)
        acc_div_tot = acc_d24 + acc_d25 + acc_d26
        acc_div_yield = (acc_div_tot / acc_buy * 100) if acc_buy > 0 else 0.0

        acc_obj["principal"] = f"₩ {int(acc_buy):,}"
        acc_obj["evalCum"] = f"₩ {int(acc_eval):,}"
        acc_obj["buyCum"] = f"₩ {int(acc_buy):,}"
        acc_obj["retNoDiv"] = f"{acc_no_div_ret:+.2f}%"
        acc_obj["divYield"] = f"+{acc_div_yield:.2f}%"
        acc_obj["retCum"] = f"{(acc_no_div_ret + acc_div_yield):+.2f}%"
        acc_obj["d26"] = f"₩ {acc_d26:,}"
        acc_obj["divTotal"] = f"₩ {acc_div_tot:,}"

    # 4. 마커 기반 안전 치환
    html = replace_marked_json(
        html, "/* __START_DIV_MATRIX__ */", "/* __END_DIV_MATRIX__ */", "divMatrixAccounts", div_accounts
    )
    html = replace_marked_json(
        html, "/* __START_HOLDINGS_DATA__ */", "/* __END_HOLDINGS_DATA__ */", "holdingsData", holdings
    )

    # 5. 상단 요약 카드 수치 치환 (고유 ID 기반 안전 치환)
    total_profit = total_eval - total_buy
    total_ret = (total_profit / total_buy * 100) if total_buy > 0 else 0.0
    covered_pct = (covered_call_eval / total_eval * 100) if total_eval > 0 else 0.0
    recent_3m_div = sum(sum(a["monthly"][8:11]) for a in div_accounts)
    nov_total_div = sum(a["monthly"][10] for a in div_accounts)

    sign_char = "▲ +" if total_profit >= 0 else "▼ -"
    sub_cls = "up" if total_profit >= 0 else "down"

    html = re.sub(
        r'(<div class="summary-val" id="sumTotalEval"[^>]*>).*?(</div>)',
        lambda m: f"{m.group(1)}₩ {int(total_eval):,}{m.group(2)}",
        html, count=1
    )
    html = re.sub(
        r'<div class="summary-sub (?:up|down)" id="sumTotalSub">.*?</div>',
        lambda m: f'<div class="summary-sub {sub_cls}" id="sumTotalSub">{sign_char}₩ {abs(int(total_profit)):,} ({total_ret:+.2f}%)</div>',
        html, count=1
    )
    html = re.sub(
        r'(<div class="summary-val" id="sumCoveredVal"[^>]*>).*?(</div>)',
        lambda m: f"{m.group(1)}₩ {int(covered_call_eval):,} ({covered_pct:.2f}%){m.group(2)}",
        html, count=1
    )
    html = re.sub(
        r'(<div class="summary-val" id="sum3mDivVal"[^>]*>).*?(</div>)',
        lambda m: f"{m.group(1)}₩ {int(recent_3m_div):,}{m.group(2)}",
        html, count=1
    )
    html = re.sub(
        r'(<div class="summary-sub" id="sum3mDivSub"[^>]*>).*?(</div>)',
        lambda m: f"{m.group(1)}월평균 약 {int(recent_3m_div/3):,}원 현금흐름{m.group(2)}",
        html, count=1
    )
    html = re.sub(
        r'(<div class="summary-val" id="sumCurMonthVal"[^>]*>).*?(</div>)',
        lambda m: f"{m.group(1)}₩ {int(nov_total_div):,}{m.group(2)}",
        html, count=1
    )

    # 6. 마지막 갱신 일시 (KST) 반영
    kst = pytz.timezone('Asia/Seoul')
    now_kst = datetime.now(kst).strftime("%Y-%m-%d %H:%M:%S")
    html = re.sub(
        r'마지막 갱신: <strong id="lastUpdatedTime"[^>]*>.*?</strong>',
        lambda m: f'마지막 갱신: <strong id="lastUpdatedTime" style="color:#ffffff; font-family:monospace; font-size:0.88rem;">{now_kst} (자동 마감 확정)</strong>',
        html, count=1
    )

    # 7. 두 HTML 파일 동시 저장
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html)
    with open("etf_portfolio_dashboard_final.html", "w", encoding="utf-8") as f:
        f.write(html)

    print(f"갱신 완료! 총 평가 ₩ {total_eval:,.0f} ({total_ret:+.2f}%) / 11월 배당 ₩ {nov_total_div:,.0f}")

if __name__ == "__main__":
    update_dashboard()
