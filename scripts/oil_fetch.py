#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全国油价抓取：36 价区 × (89/92/95 号汽油 + 0 号柴油) + 本轮涨跌 + 调价轮次 + 下次调价窗口
仅用 Python 标准库，可直接嵌入每日同步脚本（如 Gitee Go 定时流水线）。

主源：xxapi 免费油价接口 https://v2.xxapi.cn/api/oilPrice
  - 无需 Key、无需特殊请求头（默认 urllib UA 即可），单次 GET 返回 31 省区市
  - 字段：date=本轮生效日，n89/n92/n95/n98/n0=价格(元/升)，n89Change 等=本轮涨跌
  - 实测：2026-11-26 24:00 调价生效后，time 字段为 2026-11-27 01:18（约 1.3 小时更新）
  - 缺口：内蒙古/辽宁/吉林/黑龙江/河南/湖北/新疆 的 n89=0（上游未公布 89 号）
补源：
  - 下次调价窗口：蛙蛙工具 API https://www.iamwawa.cn/oilprice/api?area=all 的 next_update_time
    （其价格有 4 省滞后一轮的问题，仅取 next_update_time 并做上海交叉校验，不作价格主源）
  - 四川三价区：四川省发改委通知公告列表 -> 最新成品油通知 -> docx 价格表附件（官方精确值）
价区拼法（差价法，差价源于固定吨价差，跨轮次稳定，±0.01 舍入波动）：
  - 四川二/三价区：优先用发改委 docx 精确值；失败时用差价（吨差 +100/+200 元/吨）
  - 西藏昌都/阿里：拉萨价 + 差价；陕西陕南：中北部价 + 差价
  - 7 省 89 号缺口：用上一轮存值滚动：新89 = 旧89 + (本轮92涨跌 + 当轮89/92涨跌差中位数)
    冷启动（无存值）用 92 - 0.545（24 省 92-89 价差中位数）估算并标记 estimated
用法：
  from oil_fetch import fetch_oil_data
  result = fetch_oil_data(prev=result_of_last_run)   # prev 为上一轮返回的 dict，可为 None
  # result: {"round_date": "2026-11-27", "next_window": "2026-12-10 24:00",
  #          "zones": {价区名: {"p89":..,"p92":..,"p95":..,"p0":..,
  #                            "c89":..,"c92":..,"c95":..,"c0":..,"estimated":[...]}},
  #          "warnings": [...]}
"""
import json
import re
import statistics
import urllib.parse
import urllib.request
import zipfile
import io
from datetime import date, timedelta

XXAPI_URL = "https://v2.xxapi.cn/api/oilPrice"
IAMWAWA_URL = "https://www.iamwawa.cn/oilprice/api?area=all"
SC_LIST_URL = "https://fgw.sc.gov.cn/sfgw/tzgg/olist.shtml"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

# xxapi regionName -> 价区名（36 价区中的省级基准区）
REGION_TO_ZONE = {
    "上海市": "上海", "北京市": "北京", "天津市": "天津", "河北省": "河北",
    "山西省": "山西", "内蒙古": "内蒙古（呼和浩特价）", "辽宁省": "辽宁",
    "吉林省": "吉林", "黑龙江省": "黑龙江", "江苏省": "江苏", "浙江省": "浙江",
    "安徽省": "安徽", "福建省": "福建", "江西省": "江西", "山东省": "山东",
    "河南省": "河南", "湖北省": "湖北", "湖南省": "湖南", "广东省": "广东",
    "广西": "广西", "海南省": "海南（含通行附加费）", "重庆市": "重庆",
    "四川省": "四川一价区（成都等）", "贵州省": "贵州（贵阳价）",
    "云南省": "云南（昆明价）", "西藏": "西藏·拉萨价区",
    "陕西省": "陕西·关中及陕北", "甘肃省": "甘肃",
    "青海省": "青海（西宁价）", "宁夏": "宁夏", "新疆": "新疆",
}

# 子价区差价（元/升，相对省级基准区）。来源：2026-11-26 轮各省发改委通知实测。
# 四川：省发改委价格表 docx（吨差二价区+100、三价区+200 元/吨）
# 西藏：自治区发改委通知（昌都吨差约+269、阿里约+536 元/吨，汽油口径）
# 陕西：省发改委通告（陕南汽油吨差+106 元/吨；柴油按“省内其他市场”吨差+200 元/吨）
ZONE_DELTAS = {
    "四川二价区（攀枝花、凉山等）": ("四川一价区（成都等）", {"p89": 0.07, "p92": 0.08, "p95": 0.07, "p0": 0.09}),
    "四川三价区（甘孜等）":       ("四川一价区（成都等）", {"p89": 0.15, "p92": 0.15, "p95": 0.15, "p0": 0.17}),
    "西藏·昌都":                 ("西藏·拉萨价区",       {"p89": 0.17, "p92": 0.18, "p95": 0.18, "p0": 0.21}),
    "西藏·阿里":                 ("西藏·拉萨价区",       {"p89": 0.35, "p92": 0.38, "p95": 0.40, "p0": 0.41}),
    "陕西·陕南":                 ("陕西·关中及陕北",     {"p89": 0.08, "p92": 0.08, "p95": 0.08, "p0": 0.17}),
}
# 说明：陕西柴油分“西安市区价/省内其他市场价”两档。基准区（关中及陕北）取西安市区价
# （与 xxapi 陕西 0 号一致，中心城市口径）；陕南取其他市场价（+0.17）。如需关中及陕北
# 柴油改用其他市场价，把基准区 p0 改为 +0.17 即可。

ZONE_ORDER = [
    "上海", "北京", "天津", "河北", "山西", "内蒙古（呼和浩特价）", "辽宁", "吉林",
    "黑龙江", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南",
    "广东", "广西", "海南（含通行附加费）", "重庆", "四川一价区（成都等）",
    "四川二价区（攀枝花、凉山等）", "四川三价区（甘孜等）", "贵州（贵阳价）",
    "云南（昆明价）", "西藏·拉萨价区", "西藏·昌都", "西藏·阿里", "陕西·关中及陕北",
    "陕西·陕南", "甘肃", "青海（西宁价）", "宁夏", "新疆",
]

# 法定节假日（非工作日，不计入 10 个工作日调价周期）。按年维护；调休上班日需从集合中移除。
HOLIDAYS = {
    # 2026 年剩余 + 2027 年（以国务院办公厅公布为准，脚本上线前请核对当年安排）
    "2026-12-25",  # 示例占位：圣诞非中国法定假日，实际使用时删除此行
}
HOLIDAYS.discard("2026-12-25")


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _get_json(url, timeout=20):
    return json.loads(_get(url, timeout).decode("utf-8"))


def fetch_xxapi():
    """返回 (round_date_str, {价区名: {p89,p92,p95,p0,c89,c92,c95,c0}})。"""
    d = _get_json(XXAPI_URL)
    if d.get("code") != 200 or not d.get("data"):
        raise RuntimeError(f"xxapi 返回异常: code={d.get('code')} msg={d.get('msg')}")
    rows = d["data"]
    if len(rows) != 31:
        raise RuntimeError(f"xxapi 地区数异常: {len(rows)}（应为 31）")
    dates = {r["date"] for r in rows}
    if len(dates) != 1:
        raise RuntimeError(f"xxapi 各省 date 不一致: {dates}")
    zones = {}
    for r in rows:
        name = REGION_TO_ZONE.get(r["regionName"])
        if not name:
            continue
        z = {
            "p89": float(r["n89"]), "p92": float(r["n92"]),
            "p95": float(r["n95"]), "p0": float(r["n0"]),
            "c89": float(r["n89Change"]), "c92": float(r["n92Change"]),
            "c95": float(r["n95Change"]), "c0": float(r["n0Change"]),
            "estimated": [],
        }
        for k in ("p92", "p95", "p0"):
            if not (4.0 <= z[k] <= 15.0):
                raise RuntimeError(f"{name} {k}={z[k]} 超出合理区间")
        for k in ("c89", "c92", "c95", "c0"):
            if not (-1.5 <= z[k] <= 1.5):
                raise RuntimeError(f"{name} {k}={z[k]} 超出合理区间")
        zones[name] = z
    if len(zones) != 31:
        raise RuntimeError(f"价区映射后数量异常: {len(zones)}")
    return rows[0]["date"], zones


def fill_missing_p89(zones, prev_zones, same_round=False):
    """补 7 省缺失的 89 号价（n89=0）。滚动法优先，冷启动用价差中位数估算。
    same_round=True（与上一轮同轮次重跑）时直接沿用存值，避免重复滚动。"""
    offsets = [round(z["c89"] - z["c92"], 2) for z in zones.values() if z["p89"] > 0]
    spreads = [round(z["p92"] - z["p89"], 2) for z in zones.values() if z["p89"] > 0]
    offset = statistics.median(offsets) if offsets else 0.02
    spread = statistics.median(spreads) if spreads else 0.545
    for name, z in zones.items():
        if z["p89"] > 0:
            continue
        prev_z = (prev_zones or {}).get(name, {})
        if same_round and prev_z.get("p89"):
            z["p89"] = prev_z["p89"]
            z["c89"] = prev_z.get("c89", round(z["c92"] + offset, 2))
            z["estimated"] = list(prev_z.get("estimated", []))
            continue
        z["c89"] = round(z["c92"] + offset, 2)
        prev_p89 = prev_z.get("p89")
        if prev_p89:
            z["p89"] = round(prev_p89 + z["c89"], 2)
            z["estimated"].append("p89(滚动估算)")
        else:
            z["p89"] = round(z["p92"] - spread, 2)
            z["estimated"].append("p89(价差估算)")
    return zones


def expand_subzones(zones, prev_zones, warnings, same_round=False):
    """用差价法生成四川二/三价区、西藏昌都/阿里、陕西陕南；与滚动法交叉校验。"""
    for zone, (base, deltas) in ZONE_DELTAS.items():
        b = zones[base]
        z = {"estimated": []}
        for pk, ck in (("p89", "c89"), ("p92", "c92"), ("p95", "c95"), ("p0", "c0")):
            z[pk] = round(b[pk] + deltas[pk], 2)
            z[ck] = b[ck]
            if same_round:
                continue
            prev_p = (prev_zones or {}).get(zone, {}).get(pk)
            if prev_p:
                rolled = round(prev_p + b[ck], 2)
                if abs(rolled - z[pk]) > 0.01:
                    warnings.append(f"{zone} {pk} 差价法={z[pk]} 与滚动法={rolled} 相差>0.01，建议核对发改委通知")
        zones[zone] = z
    return zones


def fetch_sichuan_official():
    """抓四川省发改委最新成品油通知的 docx 价格表，返回三价区精确价；失败返回 None。
    通知一般在调价日下午发布（24:00 生效前），列表页按日期倒序。"""
    try:
        html = _get(SC_LIST_URL).decode("utf-8", "ignore")
        m = re.search(r'href="(/sfgw/tzgg/\d{4}/\d{1,2}/\d{1,2}/[0-9a-f]+\.shtml)"[^>]*>[^<]*成品油价格', html)
        if not m:
            return None
        page_url = "https://fgw.sc.gov.cn" + m.group(1)
        page = _get(page_url).decode("utf-8", "ignore")
        dm = re.search(r'href="([^"]+\.docx)"', page)
        if not dm:
            return None
        docx_url = urllib.parse.urljoin(page_url, urllib.parse.quote(dm.group(1), safe="/%"))
        raw = _get(docx_url, timeout=30)
        xml = zipfile.ZipFile(io.BytesIO(raw)).read("word/document.xml").decode("utf-8")
        result = {}
        grade_map = {"89": "p89", "92": "p92", "95": "p95", "0": "p0"}
        for row in re.findall(r"<w:tr.*?</w:tr>", xml, re.S):
            cells = ["".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", c)).strip()
                     for c in re.findall(r"<w:tc.*?</w:tc>", row, re.S)]
            if not cells:
                continue
            gm = re.match(r"(89|92|95|0)", cells[0])
            if not gm or len(cells) < 10:
                continue
            pk = grade_map[gm.group(1)]
            # 列序: 品名 | 一价区批发/吨 零售/吨 零售/升 | 二价区... | 三价区...
            for zone, idx in (("四川一价区（成都等）", 3), ("四川二价区（攀枝花、凉山等）", 6), ("四川三价区（甘孜等）", 9)):
                try:
                    result.setdefault(zone, {})[pk] = float(cells[idx])
                except (ValueError, IndexError):
                    pass
        return result or None
    except Exception:
        return None


def apply_sichuan_official(zones, warnings):
    official = fetch_sichuan_official()
    if not official:
        warnings.append("四川发改委价格表抓取失败，二/三价区使用差价法")
        return zones
    for zone, prices in official.items():
        if zone in zones:
            for pk, v in prices.items():
                if abs(zones[zone][pk] - v) > 0.005:
                    warnings.append(f"{zone} {pk} 差价法={zones[zone][pk]} 已被发改委官方值 {v} 覆盖")
                zones[zone][pk] = v
    return zones


def add_working_days(start, n, holidays=HOLIDAYS):
    """start 之后第 n 个工作日（跳过周六日与 holidays 中的日期）。"""
    d, added = start, 0
    while added < n:
        d += timedelta(days=1)
        if d.weekday() < 5 and d.isoformat() not in holidays:
            added += 1
    return d


def compute_next_window(round_date_str):
    """下次调价窗口 = 本轮调价日（生效日前一天）之后第 10 个工作日 24:00。"""
    eff = date.fromisoformat(round_date_str)
    window = add_working_days(eff - timedelta(days=1), 10)
    return f"{window.isoformat()} 24:00"


def fetch_next_window(round_date_str, zones, warnings):
    """优先取蛙蛙 API 的 next_update_time 并与工作日推算互校；失败用推算值。"""
    computed = compute_next_window(round_date_str)
    try:
        d = _get_json(IAMWAWA_URL)
        nxt = d["data"]["next_update_time"]  # 形如 "2026-12-10 24:00"
        # 交叉校验：蛙蛙上海 92 号应与主源一致，否则其 next_update_time 也可能未更新
        sh = next((r for r in d["data"]["list"] if r["name"] == "上海"), None)
        if sh and abs(float(sh["p92"]) - zones["上海"]["p92"]) > 0.005:
            warnings.append(f"蛙蛙上海92号={sh['p92']} 与主源={zones['上海']['p92']} 不一致，其下次调价时间仅供参考")
            return computed
        if nxt[:10] != computed[:10]:
            warnings.append(f"蛙蛙下次调价={nxt} 与工作日推算={computed} 不一致，采用蛙蛙值")
        return nxt
    except Exception as e:
        warnings.append(f"蛙蛙 API 获取下次调价失败（{e}），使用工作日推算")
        return computed


def fetch_oil_data(prev=None):
    """主入口。prev 为上一轮 fetch_oil_data 的返回值（用于 89 号滚动与价区校验），可为 None。"""
    warnings = []
    prev_zones = (prev or {}).get("zones")
    round_date, zones = fetch_xxapi()
    same_round = bool(prev) and prev.get("round_date") == round_date
    zones = fill_missing_p89(zones, prev_zones, same_round=same_round)
    zones = expand_subzones(zones, prev_zones, warnings, same_round=same_round)
    zones = apply_sichuan_official(zones, warnings)
    next_window = fetch_next_window(round_date, zones, warnings)
    ordered = {name: zones[name] for name in ZONE_ORDER}
    return {"round_date": round_date, "next_window": next_window,
            "zones": ordered, "warnings": warnings}


if __name__ == "__main__":
    result = fetch_oil_data()
    print(f"调价轮次（生效日）: {result['round_date']}  下次调价: {result['next_window']}")
    print(f"{'价区':<22}{'89号':>7}{'92号':>7}{'95号':>7}{'0号柴油':>9}  92涨跌")
    for name, z in result["zones"].items():
        est = " *" if z["estimated"] else ""
        print(f"{name:<22}{z['p89']:>7.2f}{z['p92']:>7.2f}{z['p95']:>7.2f}{z['p0']:>9.2f}  {z['c92']:+.2f}{est}")
    print("警告:", result["warnings"] or "无")
    json.dump(result, open("/tmp/oil_result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
