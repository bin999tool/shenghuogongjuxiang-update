#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生活工具箱更新清单每日数据同步（GitHub Actions 版）。

在仓库根目录运行：读取 update-manifest.json，保留全部版本字段
（app/versionCode/versionName/apkUrl/apkMirrors/manifestFileUrl/notes/updatedAt），
只更新 data 段（dataUpdatedAt、oil、metals），校验通过后写回同一文件。

数据来源：
- 油价：v2.xxapi.cn 免费接口（31 省直取）+ 差价法子价区 + 四川发改委价格表校准
  + 蛙蛙 API 下次调价时间（见同目录 oil_fetch.py）。
- 金属：新浪财经接口（上金所 Au99.99 + 沪银/沪铜/铁矿石/螺纹钢主连）。

安全规则：
- 同一调价轮次内，上海 92/95/柴油与现有值偏差 > 0.02 元 → 拒绝油价部分（只更新金属）。
- 新轮次须满足 新价 ≈ 旧价 + 涨跌（容差 0.02），不符则拒绝油价部分。
- 源站轮次倒退（roundDate 早于现有）→ 拒绝油价部分。
- 任一数据源抓取失败 → 保留对应旧数据，绝不编造；两部分都失败则不写文件。
- 金属新鲜度：源站行情时间早于清单已有值（新浪 SGE 曾停在前一日 23:59 旧值）
  → 不写新值；已有金价经沪金主连交叉核对仍最新时视为已最新（不算失败），
  否则部分成功告警。金价另与沪金主连交叉核对，偏差 >3% 拒绝。
- 7 省 89 号上游未公布：估算值不写入（保持 null，与现清单行为一致）；
  四川二/三价区、陕西陕南用差价法/官方表填值。

退出码：0 全部成功；2 部分成功（已写文件）；1 全部失败或致命错误（未写文件）。
仅用 Python 标准库。本脚本只改 update-manifest.json 的 data 段，
不碰 zaobao.json / drugs.json / apps.json（早报为编辑生成，不归脚本管）。
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

CST = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

ZONE_KEYS = [
    "上海", "北京", "天津", "河北", "山西", "内蒙古（呼和浩特价）", "辽宁", "吉林",
    "黑龙江", "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北",
    "湖南", "广东", "广西", "海南（含通行附加费）", "重庆", "四川一价区（成都等）",
    "四川二价区（攀枝花、凉山等）", "四川三价区（甘孜等）", "贵州（贵阳价）",
    "云南（昆明价）", "西藏 · 拉萨价区", "西藏 · 昌都（参考拉萨价区）",
    "西藏 · 阿里（参考拉萨价区）", "陕西 · 关中及陕北", "陕西 · 陕南", "甘肃",
    "青海（西宁价）", "宁夏", "新疆",
]


def manifest_path():
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    root = Path(__file__).resolve().parent.parent
    p = root / "update-manifest.json"
    return p if p.exists() else Path("update-manifest.json")


def http_get(url, headers=None, timeout=20):
    import urllib.request

    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- 数据源

def fetch_oil(prev_oil=None):
    """油价抓取（oil_fetch 模块）。返回 (清单 oil 段, 估算 89 号的价区名集合)。"""
    from oil_fetch import fetch_oil_data

    prev = None
    if prev_oil:
        prev = {
            "round_date": prev_oil.get("roundDate"),
            "zones": {
                name: {"p89": v[0], "p92": v[1], "p95": v[2], "p0": v[3]}
                for name, v in prev_oil["zones"].items()
                if v and v[1] is not None
            },
        }
    r = fetch_oil_data(prev=prev)
    for w in r["warnings"]:
        print(f"[oil] 警告: {w}", file=sys.stderr)
    name_map = {
        "西藏·拉萨价区": "西藏 · 拉萨价区",
        "西藏·昌都": "西藏 · 昌都（参考拉萨价区）",
        "西藏·阿里": "西藏 · 阿里（参考拉萨价区）",
        "陕西·关中及陕北": "陕西 · 关中及陕北",
        "陕西·陕南": "陕西 · 陕南",
    }
    zones = {}
    estimated_p89 = set()
    for name, z in r["zones"].items():
        key = name_map.get(name, name)
        zones[key] = [z["p89"], z["p92"], z["p95"], z["p0"]]
        if any(str(e).startswith("p89") for e in z.get("estimated", [])):
            estimated_p89.add(key)
    sh = r["zones"]["上海"]
    nw = r["next_window"]  # 形如 "2026-12-10 24:00"，24:00 即次日 00:00
    d = datetime.strptime(nw[:10], "%Y-%m-%d") + timedelta(days=1)
    next_adjust = d.strftime("%Y-%m-%dT00:00:00+08:00")
    oil = {
        "roundDate": r["round_date"],
        "nextAdjust": next_adjust,
        "zones": zones,
        "changes": {"上海": [sh["c89"], sh["c92"], sh["c95"], sh["c0"]]},
    }
    return oil, estimated_p89


def _sina_hq(codes):
    url = "https://hq.sinajs.cn/list=" + ",".join(codes)
    raw = http_get(url, headers={"Referer": "https://finance.sina.com.cn"}).decode("gbk", "replace")
    out = {}
    for line in raw.strip().split("\n"):
        if '="' not in line:
            continue
        name = line.split("hq_str_")[1].split("=")[0]
        out[name] = line.split('="', 1)[1].rstrip('";').split(",")
    return out


def _num(x):
    """整数价保持 int（与现清单风格一致），其余保留 float。"""
    f = float(x)
    return int(f) if f == int(f) else f


def _parse_dt(s):
    """解析行情时间（'2026-12-05 02:30' / '2026-12-05 02:30:00' / '2026-12-05'），失败返回 None。"""
    if not s:
        return None
    s = str(s).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=CST)
        except ValueError:
            continue
    return None


def fetch_metals(prev_metals=None):
    """新浪财经接口：上金所 Au99.99 + 沪银/沪铜/铁矿石/螺纹钢主连。
    nf_ 字段：[8]最新价 [10]昨结算 [17]日期；涨跌幅=(最新-昨结算)/昨结算。
    SGE_AU9999 字段：[3]最新价 [16]行情时间 [17]涨跌幅%。

    新鲜度规则（2026-12-05 修复：新浪 SGE 现货字段曾停在前一日 23:59 的旧值，
    无校验时会把旧价标成当日写入）：
    - 源站任一品种的行情时间早于清单已有值 → 判定源站滞后，整段不写新值；
      若已有金价经沪金主连（nf_AU0）交叉核对仍是最新（偏差 ≤3%），视为已最新，
      保留旧段并返回 status='current'（不算失败）；否则抛错走部分成功（运行标红告警）。
    - 源站不旧于已有值时，再用沪金主连交叉核对金价：偏差 >3% 视为源站异常，抛错保留旧段。
    - asOf 写金价行情日期（不再无条件写运行当天）。
    返回 (metals 段, status)，status 为 'updated' 或 'current'。"""
    hq = _sina_hq(["SGE_AU9999", "nf_AU0", "nf_AG0", "nf_CU0", "nf_I0", "nf_RB0"])
    for code in ("SGE_AU9999", "nf_AG0", "nf_CU0", "nf_I0", "nf_RB0"):
        if code not in hq or len(hq[code]) < 18:
            raise RuntimeError(f"新浪接口缺少 {code} 数据")

    au = hq["SGE_AU9999"]
    gold_price = float(au[3])
    gold_pct = float(au[17].rstrip("%"))
    if gold_price <= 0 or abs(gold_pct) > 30:
        raise RuntimeError(f"黄金价格异常: {gold_price}/{gold_pct}")
    gold_dt = _parse_dt(au[16])
    if gold_dt is None:
        raise RuntimeError(f"黄金行情时间无法解析: {au[16]!r}")
    now = datetime.now(CST)
    if gold_dt > now + timedelta(hours=1):
        raise RuntimeError(f"黄金行情时间在未来: {au[16]}")

    fut_codes = {"silver": "nf_AG0", "copper": "nf_CU0", "ironOre": "nf_I0", "rebar": "nf_RB0"}
    fut_dates = {}
    for key, code in fut_codes.items():
        d = _parse_dt(hq[code][17])
        if d is None:
            raise RuntimeError(f"{code} 行情日期无法解析: {hq[code][17]!r}")
        fut_dates[key] = d.date()

    prev = prev_metals or {}
    prev_gold_dt = _parse_dt((prev.get("gold") or {}).get("quoteTime"))
    prev_gold_price = (prev.get("gold") or {}).get("price")

    # 沪金主连交叉核对（仅作校验，不替代上金所现货价）
    au0_price = au0_date = None
    if "nf_AU0" in hq and len(hq["nf_AU0"]) >= 18:
        try:
            au0_price = float(hq["nf_AU0"][8])
            d = _parse_dt(hq["nf_AU0"][17])
            au0_date = d.date() if d else None
            if au0_price <= 0:
                au0_price = None
        except (TypeError, ValueError):
            au0_price = None

    def prev_is_current():
        """已有金价是否仍是最新：沪金主连日期不旧于已有金价日期且偏差 ≤3%。"""
        if prev_gold_dt is None or not prev_gold_price:
            return False
        if (now.date() - prev_gold_dt.date()).days > 4:
            return False
        if au0_price is None or au0_date is None:
            return False
        if au0_date < prev_gold_dt.date():
            return False
        return abs(float(prev_gold_price) - au0_price) / au0_price <= 0.03

    stale = []
    if prev_gold_dt is not None and gold_dt < prev_gold_dt:
        stale.append(f"金价源站时间 {au[16][:16]} 早于已有 {prev['gold']['quoteTime']}")
    for key, code in fut_codes.items():
        pd = _parse_dt((prev.get(key) or {}).get("quoteTime"))
        if pd is not None and fut_dates[key] < pd.date():
            stale.append(f"{code} 源站日期 {fut_dates[key]} 早于已有 {pd.date()}")
    if stale:
        if prev_is_current():
            print(f"[metals] 源站滞后（{'; '.join(stale)}），已有金价经沪金主连核对仍最新，保留旧段", file=sys.stderr)
            return prev_metals, "current"
        raise RuntimeError("源站行情滞后且已有数据无法确认最新: " + "; ".join(stale))

    if (now.date() - gold_dt.date()).days > 4:
        raise RuntimeError(f"黄金行情过旧: {au[16]}")
    if au0_price is not None and au0_date is not None and (now.date() - au0_date).days <= 4:
        dev = abs(gold_price - au0_price) / au0_price
        if dev > 0.03:
            raise RuntimeError(f"金价与沪金主连偏差过大: 现货 {gold_price} vs 主连 {au0_price}（{dev:.1%}）")

    def fut(code, source):
        f = hq[code]
        latest, prev_settle = float(f[8]), float(f[10])
        if latest <= 0 or prev_settle <= 0:
            raise RuntimeError(f"{code} 价格异常: {latest}/{prev_settle}")
        pct = round((latest - prev_settle) / prev_settle * 100, 2)
        if abs(pct) > 30:
            raise RuntimeError(f"{code} 涨跌幅异常: {pct}")
        return {"price": _num(latest), "changePct": pct, "source": source, "quoteTime": f[17]}

    return {
        "asOf": gold_dt.strftime("%Y-%m-%d"),
        "gold": {
            "price": _num(gold_price),
            "changePct": gold_pct,
            "source": "上海黄金交易所",
            "quoteTime": au[16][:16],  # "2026-12-04 00:49:34" -> "2026-12-04 00:49"
        },
        "silver": fut("nf_AG0", "沪银主连"),
        "copper": fut("nf_CU0", "沪铜主连"),
        "ironOre": fut("nf_I0", "铁矿石主连"),
        "rebar": fut("nf_RB0", "螺纹钢主连"),
    }, "updated"


# ---------------------------------------------------------------- 校验与组装

def validate_oil(old_oil, new_oil):
    """返回 (ok, reason)。轮次倒退拒绝 + 同轮次防覆盖 + 新轮次涨跌核对。"""
    old_sh = old_oil["zones"]["上海"]
    new_sh = new_oil["zones"].get("上海")
    if not new_sh or any(v is None for v in new_sh):
        return False, "新数据缺上海价"
    if (new_oil.get("roundDate") or "") < (old_oil.get("roundDate") or ""):
        return False, f"源站轮次倒退: {old_oil.get('roundDate')} -> {new_oil.get('roundDate')}"
    if new_oil.get("roundDate") == old_oil.get("roundDate"):
        for i, name in ((1, "92号"), (2, "95号"), (3, "柴油")):
            if abs(new_sh[i] - old_sh[i]) > 0.02:
                return False, f"同轮次上海{name}偏差过大: {old_sh[i]} -> {new_sh[i]}"
        return True, "同轮次校验通过"
    ch = (new_oil.get("changes") or {}).get("上海")
    if ch:
        for i in range(4):
            if ch[i] is not None and old_sh[i] is not None and abs((old_sh[i] + ch[i]) - new_sh[i]) > 0.02:
                return False, f"新轮次涨跌核对不符 idx={i}: 旧{old_sh[i]}+涨跌{ch[i]} != 新{new_sh[i]}"
    return True, "新轮次校验通过"


def merge_zones(old_zones, new_zones, estimated_p89):
    """36 价区全量输出：新数据有的用新的，缺的保留旧值。
    估算的 89 号价不写入：旧值为空则保持 null（不拿估算冒充公布价）。"""
    out = {}
    for k in ZONE_KEYS:
        new_v = new_zones.get(k)
        old_v = old_zones.get(k)
        if new_v:
            v = list(new_v)
            if k in estimated_p89 and (not old_v or old_v[0] is None):
                v[0] = None
            out[k] = v
        else:
            out[k] = old_v or [None, None, None, None]
    return out


def main():
    path = manifest_path()
    try:
        with open(path, encoding="utf-8") as f:
            manifest = json.load(f)
        data = manifest["data"]
        old_oil = data["oil"]
    except Exception as e:  # noqa: BLE001
        print(f"[fatal] 清单读取失败: {e}", file=sys.stderr)
        sys.exit(1)

    oil_ok = metals_ok = False

    try:
        new_oil, estimated_p89 = fetch_oil(prev_oil=old_oil)
        ok, reason = validate_oil(old_oil, new_oil)
        if ok:
            new_oil["zones"] = merge_zones(old_oil["zones"], new_oil["zones"], estimated_p89)
            if not new_oil.get("changes"):
                new_oil["changes"] = old_oil.get("changes", {})
            data["oil"] = new_oil
            oil_ok = True
            print(f"[oil] 已更新: {reason}; 轮次 {new_oil['roundDate']}, 上海 {new_oil['zones']['上海']}")
        else:
            print(f"[oil] 拒绝更新（保留旧油价）: {reason}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"[oil] 抓取失败，保留旧数据: {e}", file=sys.stderr)

    try:
        metals, m_status = fetch_metals(prev_metals=data.get("metals"))
        data["metals"] = metals
        metals_ok = True
        if m_status == "current":
            print(f"[metals] 已有数据为最新（金 {metals['gold']['price']} @ {metals['gold']['quoteTime']}），不覆盖")
        else:
            print(f"[metals] 已更新: 金 {metals['gold']['price']}, 银 {metals['silver']['price']}")
    except Exception as e:  # noqa: BLE001
        print(f"[metals] 抓取失败，保留旧数据: {e}", file=sys.stderr)

    if not oil_ok and not metals_ok:
        print("[done] 油价与金属均未更新，不写文件", file=sys.stderr)
        sys.exit(1)

    data["dataUpdatedAt"] = datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    print(f"[done] dataUpdatedAt={data['dataUpdatedAt']} oil_ok={oil_ok} metals_ok={metals_ok}")
    sys.exit(0 if (oil_ok and metals_ok) else 2)


if __name__ == "__main__":
    main()
