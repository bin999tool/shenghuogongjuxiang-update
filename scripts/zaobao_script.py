#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
纯脚本每日早报生成器（与 AI 版并行试跑，产出对照文件 zaobao-script.json）。

流程：抓公开 RSS -> 时间窗过滤 -> 国内政治硬过滤 -> 7 天去重 ->
关键词分板块 -> 板块内打分 -> 组装与 zaobao.json 相同结构的 JSON。

新闻源（2026-12-04 实测可达，失败自动跳过并记日志）：
  中新网: scroll-news / importnews / society / culture / life / edu /
          finance / health / world
  科技数码: IT之家 / cnBeta / Solidot / 少数派 / 爱范儿 / 量子位 /
            雷锋网 / 极客公园 / 钛媒体
  国际: BBC 中文 / 德国之声中文 / 中新网国际
不可用源（实测 404/停更/403，勿再加）：人民网 RSS（2025-06 停更）、
新华社/央视/第一财经/澎湃/财联社（无公开 RSS）、RSSHub 公共实例（403）、
36氪/机器之心/观察者网（feed 返回 HTML）、新浪/网易 RSS（2018 停更）。

用法：python3 zaobao_script.py [--out zaobao-script.json] [--seen zaobao-script-seen.json]
仅用标准库，可在 GitHub Actions 直接运行。
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

CST = timezone(timedelta(hours=8))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "Chrome/120 Safari/537.36")

FEEDS = [
    ("中新网滚动", "https://www.chinanews.com.cn/rss/scroll-news.xml", None),
    ("中新网要闻", "https://www.chinanews.com.cn/rss/importnews.xml", None),
    ("中新网社会", "https://www.chinanews.com.cn/rss/society.xml", "domestic"),
    ("中新网文化", "https://www.chinanews.com.cn/rss/culture.xml", "domestic"),
    ("中新网生活", "https://www.chinanews.com.cn/rss/life.xml", "domestic"),
    ("中新网教育", "https://www.chinanews.com.cn/rss/edu.xml", "domestic"),
    ("中新网财经", "https://www.chinanews.com.cn/rss/finance.xml", "finance"),
    ("中新网健康", "https://www.chinanews.com.cn/rss/health.xml", "health"),
    ("中新网国际", "https://www.chinanews.com.cn/rss/world.xml", "world"),
    ("IT之家", "https://www.ithome.com/rss/", "digital"),
    ("cnBeta", "https://www.cnbeta.com.tw/backend.php", "digital"),
    ("Solidot", "https://www.solidot.org/index.rss", "ai"),
    ("少数派", "https://sspai.com/feed", "digital"),
    ("爱范儿", "https://www.ifanr.com/feed", "digital"),
    ("量子位", "https://www.qbitai.com/feed", "ai"),
    ("雷锋网", "https://www.leiphone.com/feed", "ai"),
    ("极客公园", "https://www.geekpark.net/rss", "ai"),
    ("钛媒体", "https://www.tmtpost.com/rss.xml", "finance"),
    ("BBC中文", "https://feeds.bbci.co.uk/zhongwen/simp/rss.xml", "world"),
    ("德国之声", "https://rss.dw.com/rdf/rss-chi-all", "world"),
]

SECTIONS = [
    ("ai", "AI与科技"),
    ("health", "养生健康"),
    ("domestic", "国内热点"),
    ("finance", "财经消费"),
    ("world", "国际热点"),
    ("digital", "手机数码与汽车"),
]

POLITICIANS = [
    "习近平", "李强", "赵乐际", "王沪宁", "蔡奇", "丁薛祥", "李希", "韩正",
    "马兴瑞", "王毅", "张又侠", "何卫东", "刘国中", "张国清", "刘伟",
    "谌贻琴", "吴政隆", "石泰峰", "李书磊", "李干杰", "陈文清", "陈吉宁",
    "尹力", "袁家军", "黄坤明", "陈敏尔", "胡春华", "王小洪", "郑栅洁",
    "潘功胜", "蓝佛安", "怀进鹏", "王文涛", "金壮龙", "李乐成", "陆昊",
]
POLITICS_KW = [
    "政治局", "中共中央", "党中央", "国务院", "全国人大", "全国政协",
    "中央纪委", "中央军委", "总书记", "国家主席", "副总理", "国务委员",
    "国务院总理", "省委书记", "市委书记", "自治区主席", "党委", "纪委",
    "巡视", "统战", "组织部", "宣传部", "政法委", "人大常委会", "两会",
    "党代会", "中央全会", "政府工作报告", "国防部", "外交部", "公安部",
    "司法部", "最高人民法院", "最高人民检察院", "解放军", "武警部队",
    "阅兵", "反腐", "落马", "双开", "留置审查", "党和国家领导人",
    "重要讲话精神", "批示精神", "部长", "省长", "市长", "县长",
    "书记", "监察委", "政治建设", "党建", "从严治党", "检察院", "检察官", "普法宣传", "政法",
]
PRAISE_KW = ["伟大领袖", "英明决策", "英明领导", "光辉思想", "丰功伟绩", "千秋伟业", "万岁"]

SECTION_KW = {
    "ai": ["人工智能", "AI", "大模型", "芯片", "半导体", "机器人", "算法", "算力",
           "ChatGPT", "OpenAI", "英伟达", "GPU", "量子", "航天", "卫星", "火箭",
           "5G", "6G", "云计算", "开源", "编程", "软件", "智能体",
           "光刻", "晶圆", "服务器", "数据中心", "机器学习",
           "深度学习", "神经网络", "人形机器人", "无人机", "低空经济", "北斗",
           "空间站", "探月", "火星", "科学", "科研", "实验室", "诺贝尔"],
    "health": ["健康", "养生", "医生", "医院", "疾病", "癌症", "肿瘤", "疫苗", "睡眠",
               "饮食", "运动", "血压", "血糖", "感冒", "流感", "中医", "药物", "体检",
               "心理", "长寿", "营养", "减肥", "心脏", "肺", "肾", "肝", "胃",
               "骨骼", "视力", "口腔", "牙齿", "皮肤", "过敏", "病毒", "细菌", "感染",
               "手术", "治疗", "康复", "保健", "食疗", "失眠",
               "抑郁", "焦虑", "老年", "孕妇", "生育"],
    "domestic": ["社会", "民生", "教育", "文化", "博物馆", "考古", "非遗", "节日",
                 "救援", "消防", "地震", "洪水", "台风", "学校", "学生", "高考", "中考",
                 "就业", "社保", "医保", "养老", "社区", "农民", "丰收", "演出", "电影",
                 "图书", "展览", "文物", "古迹", "旅游", "景区", "交通", "高铁", "地铁",
                 "高速", "机场", "港口", "桥梁", "水利", "农业", "粮食",
                 "志愿者", "见义勇为", "公益", "慈善", "乡村",
                 "城市", "市民", "居民", "小区", "物业", "供暖", "供水", "供电",
                 "快递", "外卖", "打车", "公交", "停车", "食品安全", "消费者权益"],
    "finance": ["股市", "A股", "港股", "美股", "基金", "银行", "利率", "油价", "金价",
                "房价", "消费", "电商", "工资", "物价", "CPI", "GDP", "出口", "贸易",
                "营收", "上市", "融资", "补贴", "零售", "餐饮", "黄金",
                "白银", "原油", "期货", "债券", "汇率", "人民币", "美元", "存款",
                "贷款", "房贷", "公积金", "养老金", "企业", "利润", "亏损",
                "涨价", "降价", "打折", "促销", "双十一", "618",
                "直播带货", "网购", "电费", "水费", "燃气费", "票价", "速卖通", "跨境电商", "黑五", "亚马逊"],
    "world": ["美国", "日本", "欧洲", "乌克兰", "俄罗斯", "以色列", "加沙", "伊朗",
              "联合国", "欧盟", "北约", "关税", "制裁", "选举", "总统", "首相",
              "国际", "全球", "海外", "战争", "停火", "难民", "英国", "法国", "德国",
              "韩国", "印度", "澳大利亚", "加拿大", "巴西", "墨西哥", "中东", "非洲",
              "拉美", "东南亚", "白宫", "华盛顿", "东京", "伦敦", "巴黎", "柏林",
              "莫斯科", "基辅", "特朗普", "拜登", "普京", "泽连斯基", "马克龙",
              "外交", "峰会", "协议", "谈判", "冲突", "袭击", "爆炸", "枪击",
              "意大利", "西班牙", "荷兰", "瑞士", "瑞典", "挪威", "丹麦", "芬兰",
              "波兰", "捷克", "匈牙利", "希腊", "葡萄牙", "爱尔兰", "奥地利",
              "比利时", "新西兰", "新加坡", "马来西亚", "泰国", "越南", "菲律宾",
              "印尼", "巴基斯坦", "孟加拉", "斯里兰卡", "尼泊尔", "蒙古", "土耳其",
              "沙特", "阿联酋", "卡塔尔", "埃及", "南非", "尼日利亚", "肯尼亚",
              "阿根廷", "智利", "秘鲁", "哥伦比亚", "委内瑞拉", "古巴", "哈萨克斯坦"],
    "digital": ["手机", "iPhone", "华为", "小米", "苹果", "三星", "数码", "电脑",
                "平板", "耳机", "相机", "汽车", "电动车", "新能源车", "特斯拉",
                "比亚迪", "充电", "续航", "智驾", "折叠屏", "发布会", "新机", "旗舰",
                "笔记本", "显示器", "键盘", "鼠标", "手表", "手环", "VR", "AR",
                "游戏机", "主机", "显卡", "处理器", "屏幕", "电池", "快充", "影像",
                "车企", "销量", "新车", "SUV", "轿车", "皮卡", "摩托车", "电瓶车", "纯电", "混动", "燃油车", "两厢", "三厢", "MPV", "雪佛兰", "丰田", "大众", "宝马", "奔驰", "奥迪", "本田", "日产", "福特", "吉利", "长安", "奇瑞", "理想汽车", "蔚来", "小鹏", "问界",
                "操作系统", "鸿蒙", "安卓", "iOS", "Windows", "应用", "APP", "微信",
                "抖音", "快手", "小红书", "淘宝", "京东", "拼多多", "美团",
                "游戏", "GTA", "PS5", "Xbox", "Switch", "Steam", "手游", "电竞", "主机游戏"],
}

WORLD_PROBLEM_KW = ["衰退", "失业", "通胀", "罢工", "抗议", "事故", "火灾", "枪击",
                    "债务", "赤字", "关税", "制裁", "战争", "冲突", "危机", "暴跌",
                    "裁员", "倒闭", "破产", "爆炸", "袭击", "伤亡", "死亡", "被捕",
                    "丑闻", "泄漏", "停电", "短缺", "骚乱"]
US_JAPAN_KW = ["美国", "日本", "特朗普", "拜登", "白宫", "华盛顿", "东京", "美军", "日元", "美元"]
GOOD_NEWS_KW = ["突破", "创新", "增长", "丰收", "获奖", "首个", "纪录", "开通", "建成",
                "惠民", "免费", "补贴", "成功", "夺冠", "金牌", "发明", "专利",
                "增产", "新高", "里程碑", "投产", "下线", "首飞", "发射成功"]
LIFE_KW = ["价格", "免费", "补贴", "油价", "工资", "医保", "房价", "手机", "汽车",
           "健康", "电费", "票价", "降价", "涨价", "优惠", "新规", "提醒", "注意"]

QUOTES = [
    "把眼前的事做稳，远方自会靠近。", "慢慢来，比较快。",
    "日子是过出来的，不是等出来的。", "心有光芒，脚下有路。",
    "不慌不忙，自有答案。", "简单生活，认真吃饭，好好睡觉。",
    "每一次努力，都是幸运的伏笔。", "风雨之后，总有晴空。",
    "珍惜当下，就是最好的时光。", "山高路远，但每一步都算数。",
    "保持热爱，奔赴山海。", "平凡的日子，也要过得热气腾腾。",
    "心安之处，便是归途。", "一分耕耘，一分收获。",
    "阳光总在风雨后。", "脚踏实地，仰望星空。",
    "生活明朗，万物可爱。", "不负时光，不负自己。",
    "微笑面对每一天。", "路虽远，行则将至。",
]


def log(msg):
    print(f"[{datetime.now(CST):%H:%M:%S}] {msg}", flush=True)


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(2_000_000)
    head = raw[:200].decode("ascii", "ignore").lower()
    enc = "utf-8"
    m = re.search(r'encoding=["\']([\w-]+)', head)
    if m:
        enc = m.group(1)
    try:
        return raw.decode(enc, "ignore")
    except Exception:
        return raw.decode("utf-8", "ignore")


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
        if d is not None:
            if d.tzinfo is None:
                d = d.replace(tzinfo=CST)
            return d.astimezone(CST)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            d = datetime.strptime(s[:25], fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=CST)
            return d.astimezone(CST)
        except Exception:
            continue
    return None


def strip_html(text):
    if not text:
        return ""
    text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", text, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
            .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"'))
    return re.sub(r"\s+", " ", text).strip()



def parse_feed(xml_text, source, affinity):
    items = []
    try:
        root = ET.fromstring(xml_text)
    except Exception as e:
        log(f"  解析失败 {source}: {e}")
        return items
    ns = {"atom": "http://www.w3.org/2005/Atom",
          "dc": "http://purl.org/dc/elements/1.1/",
          "rss1": "http://purl.org/rss/1.0/"}
    nodes = root.findall(".//item")
    if not nodes:
        nodes = root.findall(".//atom:entry", ns)
    if not nodes:
        nodes = root.findall(".//rss1:item", ns)
    for n in nodes:
        def txt(*paths):
            for p in paths:
                el = n.find(p, ns) if ":" in p else n.find(p)
                if el is not None and el.text:
                    return el.text.strip()
            return ""
        title = strip_html(txt("title", "atom:title", "rss1:title"))
        desc = strip_html(txt("description", "atom:summary", "atom:content", "rss1:description"))
        link = txt("link", "rss1:link")
        if not link:
            el = n.find("atom:link", ns)
            if el is not None:
                link = el.get("href", "")
        date = parse_date(txt("pubDate", "atom:published", "atom:updated", "dc:date"))
        if title:
            items.append({"title": title, "desc": desc, "link": link,
                          "date": date, "source": source, "affinity": affinity})
    return items


def fingerprint(title):
    norm = re.sub(r"[\s\W_]+", "", title, flags=re.UNICODE)
    return hashlib.md5(norm.encode("utf-8")).hexdigest(), norm


def bigrams(s):
    return set(s[i:i + 2] for i in range(len(s) - 1)) if len(s) > 1 else {s}


def longest_common_substring(a, b):
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def is_politics(item):
    text = item["title"] + " " + item["desc"][:120]
    for name in POLITICIANS:
        if name in text:
            return True
    for kw in POLITICS_KW:
        if kw in text:
            return True
    for kw in PRAISE_KW:
        if kw in text:
            return True
    return False


def section_scores(item):
    text = item["title"] + " " + item["desc"][:200]
    scores = {}
    for key, kws in SECTION_KW.items():
        s = 0
        for kw in kws:
            if kw in item["title"]:
                s += 3
            elif kw in text:
                s += 1
        scores[key] = s
    if item.get("affinity"):
        scores[item["affinity"]] += 2
    return scores


def item_score(item, section, now):
    s = 0.0
    if item["date"]:
        age_h = (now - item["date"]).total_seconds() / 3600
        s += max(0.0, 12 - age_h) * 0.4
    text = item["title"] + " " + item["desc"][:200]
    nums = re.findall(r"\d+(?:\.\d+)?\s*(?:%|亿|万|元|美元|公里|吨|倍|个|人|年|天|小时|分钟)", text)
    s += min(len(nums), 4) * 1.2
    if re.search(r"\d", item["title"]):
        s += 1.5
    for kw in LIFE_KW:
        if kw in text:
            s += 0.8
    if section == "world":
        for kw in WORLD_PROBLEM_KW:
            if kw in text:
                s += 1.0
        for kw in US_JAPAN_KW:
            if kw in text:
                s += 0.7
    elif section in ("domestic", "ai", "health", "finance"):
        for kw in GOOD_NEWS_KW:
            if kw in text:
                s += 0.7
    tl = len(item["title"])
    if 10 <= tl <= 32:
        s += 1.0
    elif tl > 45:
        s -= 1.0
    if len(item["desc"]) >= 30:
        s += 1.0
    return s


def short_title(title, limit=30):
    t = re.sub(r"^【[^】]*】", "", title).strip()
    t = re.sub(r"^(快讯|突发|最新|重磅)[:：]?", "", t).strip()
    # 去掉短频道名前缀，如「中新健康 | xxx」
    m = re.match(r"^([^|｜]{2,6})[|｜]\s*(.+)$", t)
    if m:
        t = m.group(2).strip()
    if len(t) <= limit:
        return t
    cut = t[:limit]
    for sep in ("，", "、", "：", "；"):
        i = cut.rfind(sep)
        if i >= 14:
            return cut[:i]
    return cut


def short_detail(item, limit=64):
    d = item["desc"]
    if not d:
        return ""
    # 去电头套话：中新网X电（记者…）、IT之家 X月X日消息、作者｜…编辑｜…
    d = re.sub(r"^中新社?[^，。]{0,12}电[（(][^）)]*[）)]", "", d).strip()
    d = re.sub(r"^中新社?[^，。]{0,12}电[，,]?", "", d).strip()
    d = re.sub(r"^[^，。]{2,10}?\s*\d{1,2}\s*月\s*\d{1,2}\s*日消息[，,]", "", d).strip()
    d = re.sub(r"^作者[｜|][^，。]{0,30}?编辑[｜|][^\s，。]{1,6}\s*", "", d).strip()
    d = re.sub(r"^[（(][^）)]{1,14}[）)]", "", d).strip()
    d = re.sub(r"^(要闻提示|快讯)[：:]?", "", d).strip()
    if re.match(r"^\d+[.、]", d):
        core = item["title"][:6]
        pos = d.find(core)
        if pos > 0:
            d = d[pos:]
    d = re.sub(r"(点击|阅读全文|详情请|更多详情).*$", "", d).strip()
    if d == item["title"]:
        return ""
    if len(d) <= limit:
        return d if d.endswith(("。", "！", "？")) else d + "。"
    cut = d[:limit]
    for sep in ("。", "；", "，"):
        i = cut.rfind(sep)
        if i >= 20:
            return cut[:i] + "。"
    return cut + "。"


# ---------- 黄历（农历/干支/节气/建除宜忌，纯计算） ----------
LUNAR_INFO = [0x04bd8, 0x04ae0, 0x0a570, 0x054d5, 0x0d260, 0x0d950, 0x16554, 0x056a0, 0x09ad0, 0x055d2,
              0x04ae0, 0x0a5b6, 0x0a4d0, 0x0d250, 0x1d255, 0x0b540, 0x0d6a0, 0x0ada2, 0x095b0, 0x14977,
              0x04970, 0x0a4b0, 0x0b4b5, 0x06a50, 0x06d40, 0x1ab54, 0x02b60, 0x09570, 0x052f2, 0x04970,
              0x06566, 0x0d4a0, 0x0ea50, 0x06e95, 0x05ad0, 0x02b60, 0x186e3, 0x092e0, 0x1c8d7, 0x0c950,
              0x0d4a0, 0x1d8a6, 0x0b550, 0x056a0, 0x1a5b4, 0x025d0, 0x092d0, 0x0d2b2, 0x0a950, 0x0b557,
              0x06ca0, 0x0b550, 0x15355, 0x04da0, 0x0a5d0, 0x14573, 0x052d0, 0x0a9a8, 0x0e950, 0x06aa0,
              0x0aea6, 0x0ab50, 0x04b60, 0x0aae4, 0x0a570, 0x05260, 0x0f263, 0x0d950, 0x05b57, 0x056a0,
              0x096d0, 0x04dd5, 0x04ad0, 0x0a4d0, 0x0d4d4, 0x0d250, 0x0d558, 0x0b540, 0x0b5a0, 0x195a6,
              0x095b0, 0x049b0, 0x0a974, 0x0a4b0, 0x0b27a, 0x06a50, 0x06d40, 0x0af46, 0x0ab60, 0x09570,
              0x04af5, 0x04970, 0x064b0, 0x074a3, 0x0ea50, 0x06b58, 0x055c0, 0x0ab60, 0x096d5, 0x092e0,
              0x0c960, 0x0d954, 0x0d4a0, 0x0da50, 0x07552, 0x056a0, 0x0abb7, 0x025d0, 0x092d0, 0x0cab5,
              0x0a950, 0x0b4a0, 0x0baa4, 0x0ad50, 0x055d9, 0x04ba0, 0x0a5b0, 0x15176, 0x052b0, 0x0a930,
              0x07954, 0x06aa0, 0x0ad50, 0x05b52, 0x04b60, 0x0a6e6, 0x0a4e0, 0x0d260, 0x0ea65, 0x0d530,
              0x05aa0, 0x076a3, 0x096d0, 0x04afb, 0x04ad0, 0x0a4d0, 0x1d0b6, 0x0d250, 0x0d520, 0x0dd45,
              0x0b5a0, 0x056d0, 0x055b2, 0x049b0, 0x0a577, 0x0a4b0, 0x0aa50, 0x1b255, 0x06d20, 0x0ada0]
GAN = "甲乙丙丁戊己庚辛壬癸"
ZHI = "子丑寅卯辰巳午未申酉戌亥"
LUNAR_MONTHS = ["正月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "冬月", "腊月"]
LUNAR_DAYS = ["初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
              "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
              "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十"]
JIEQI_NAMES = ["小寒", "大寒", "立春", "雨水", "惊蛰", "春分", "清明", "谷雨", "立夏", "小满",
               "芒种", "夏至", "小暑", "大暑", "立秋", "处暑", "白露", "秋分", "寒露", "霜降",
               "立冬", "小雪", "大雪", "冬至"]
JIEQI_C = [5.4055, 20.12, 3.87, 18.73, 5.63, 20.646, 4.81, 20.1, 5.52, 21.04, 5.678, 21.37,
           7.108, 22.83, 7.5, 23.13, 7.646, 23.042, 8.318, 23.438, 7.438, 22.36, 7.18, 21.94]


def lunar_month_days(y, m):
    return 30 if (LUNAR_INFO[y - 1900] & (0x10000 >> m)) else 29


def lunar_leap_month(y):
    return LUNAR_INFO[y - 1900] & 0xF


def lunar_leap_days(y):
    if lunar_leap_month(y):
        return 30 if (LUNAR_INFO[y - 1900] & 0x10000) else 29
    return 0


def lunar_year_days(y):
    s = 348
    info = LUNAR_INFO[y - 1900]
    for i in range(12):
        if info & (0x8000 >> i):
            s += 1
    return s + lunar_leap_days(y)


def solar_to_lunar(dt):
    base = datetime(1900, 1, 31, tzinfo=CST)
    offset = (dt.replace(hour=0, minute=0, second=0, microsecond=0) - base).days
    y = 1900
    while y < 2100:
        yd = lunar_year_days(y)
        if offset < yd:
            break
        offset -= yd
        y += 1
    leap = lunar_leap_month(y)
    m = 1
    is_leap = False
    while m <= 12:
        if leap and m == leap and not is_leap:
            md = lunar_month_days(y, m)
            if offset < md:
                break
            offset -= md
            is_leap = True
            md = lunar_leap_days(y)
            if offset < md:
                break
            offset -= md
            is_leap = False
            m += 1
            continue
        md = lunar_month_days(y, m)
        if offset < md:
            break
        offset -= md
        m += 1
    return y, m, offset + 1, is_leap


def jieqi_dates(year):
    out = []
    months = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12]
    y = year % 100
    l = (y - 1) // 4
    for i, name in enumerate(JIEQI_NAMES):
        day = int(y * 0.2422 + JIEQI_C[i]) - l
        out.append((datetime(year, months[i], day, tzinfo=CST), name))
    return out


JIANCHU = ["建", "除", "满", "平", "定", "执", "破", "危", "成", "收", "开", "闭"]
JIANCHU_YIJI = {
    "建": ("出行、求职、见贵", "动土、开仓"),
    "除": ("清扫、就医、除旧", "嫁娶、开市"),
    "满": ("祈福、纳财、开市", "安葬、求医"),
    "平": ("修造、出行、平整", "诉讼、开仓"),
    "定": ("嫁娶、签约、入宅", "出行、诉讼"),
    "执": ("签约、立约、捕捉", "开市、出行"),
    "破": ("求医、拆卸、破屋", "嫁娶、开市、出行"),
    "危": ("安床、祭祀、纳畜", "出行、登高"),
    "成": ("嫁娶、开市、签约、出行", "诉讼、安葬"),
    "收": ("纳财、收账、入宅", "出行、开市"),
    "开": ("开市、出行、嫁娶、求职", "安葬、动土"),
    "闭": ("安葬、修造、筑堤", "开市、出行"),
}


def almanac(now):
    ly, lm, ld, is_leap = solar_to_lunar(now)
    lunar_str = "农历" + ("闰" if is_leap else "") + LUNAR_MONTHS[lm - 1] + LUNAR_DAYS[ld - 1]
    year_gz = GAN[(ly - 4) % 10] + ZHI[(ly - 4) % 12]
    jqs = jieqi_dates(now.year - 1) + jieqi_dates(now.year) + jieqi_dates(now.year + 1)
    cur_jq = None
    next_jq = None
    for d, name in jqs:
        if d <= now:
            cur_jq = (d, name)
        elif next_jq is None:
            next_jq = (d, name)
            break
    jie_only = ["立春", "惊蛰", "清明", "立夏", "芒种", "小暑", "立秋", "白露", "寒露", "立冬", "大雪", "小寒"]
    month_zhi_idx = 1
    last_jie = None
    for d, name in jqs:
        if d <= now and name in jie_only:
            last_jie = name
    if last_jie:
        month_zhi_idx = (2 + jie_only.index(last_jie)) % 12
    year_gan_idx = (ly - 4) % 10
    month_gan_start = (year_gan_idx % 5) * 2 + 2
    month_offset = (month_zhi_idx - 2) % 12
    month_gz = GAN[(month_gan_start + month_offset) % 10] + ZHI[month_zhi_idx]
    jdn = now.date().toordinal() + 1721425
    day_gz_idx = (jdn + 49) % 60
    day_gz = GAN[day_gz_idx % 10] + ZHI[day_gz_idx % 12]
    day_zhi_idx = day_gz_idx % 12
    jc = JIANCHU[(day_zhi_idx - month_zhi_idx) % 12]
    yi, ji = JIANCHU_YIJI[jc]
    jieqi_str = ""
    if cur_jq and next_jq:
        days_left = (next_jq[0].date() - now.date()).days
        jieqi_str = f"{cur_jq[1]}节气中；{next_jq[1]}在{next_jq[0].month}月{next_jq[0].day}日，还有{days_left}天"
    return {"lunar": lunar_str, "ganzhi": f"{year_gz}年 {month_gz}月 {day_gz}日",
            "jieqi": jieqi_str, "yi": yi, "ji": ji}


def build_notes(now):
    notes = []
    try:
        with open("update-manifest.json", encoding="utf-8") as f:
            m = json.load(f)
        nxt = m.get("data", {}).get("oil", {}).get("nextAdjust", "")
        if nxt:
            nd = datetime.fromisoformat(nxt)
            days = (nd.date() - now.date()).days
            if 0 <= days <= 10:
                disp = nd - timedelta(minutes=1) if (nd.hour == 0 and nd.minute == 0) else nd
                notes.append(f"{disp.month}月{disp.day}日晚油价调整窗口临近，开车的朋友留意")
    except Exception:
        pass
    if not notes:
        notes.append("新的一天，祝大家顺顺利利")
    return notes[:2]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="zaobao-script.json")
    ap.add_argument("--seen", default="zaobao-script-seen.json")
    ap.add_argument("--now", default="", help="测试用：指定当前时间 ISO")
    args = ap.parse_args()

    now = datetime.fromisoformat(args.now) if args.now else datetime.now(CST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CST)
    window_start = (now - timedelta(days=1)).replace(hour=5, minute=10, second=0, microsecond=0)
    log(f"时间窗: {window_start:%Y-%m-%d %H:%M} ~ {now:%Y-%m-%d %H:%M}")

    seen = {}
    if os.path.exists(args.seen):
        try:
            seen = json.load(open(args.seen, encoding="utf-8")).get("seen", {})
        except Exception:
            seen = {}
    cutoff = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    seen = {k: v for k, v in seen.items() if v >= cutoff}

    all_items = []
    feed_stats = []
    for name, url, affinity in FEEDS:
        try:
            xml_text = fetch(url)
            items = parse_feed(xml_text, name, affinity)
            feed_stats.append((name, len(items), "ok"))
            log(f"源 {name}: {len(items)} 条")
            all_items.extend(items)
        except Exception as e:
            feed_stats.append((name, 0, f"fail: {e}"))
            log(f"源 {name}: 抓取失败 {e}")

    kept = []
    stats = {"total": len(all_items), "no_date": 0, "out_window": 0,
             "politics": 0, "seen_dup": 0, "kept": 0}
    for it in all_items:
        if not it["date"]:
            stats["no_date"] += 1
            continue
        if it["date"] < window_start or it["date"] > now + timedelta(minutes=30):
            stats["out_window"] += 1
            continue
        if is_politics(it):
            stats["politics"] += 1
            continue
        fp, norm = fingerprint(it["title"])
        if fp in seen:
            stats["seen_dup"] += 1
            continue
        it["fp"] = fp
        it["norm"] = norm
        kept.append(it)
    stats["kept"] = len(kept)
    log(f"过滤统计: {stats}")

    by_section = {k: [] for k, _ in SECTIONS}
    world_places = [k for k in SECTION_KW["world"] if len(k) >= 2]
    for it in kept:
        scores = section_scores(it)
        best = max(scores, key=lambda k: scores[k])
        if scores[best] < 3 and it.get("affinity") != best:
            continue
        if best in ("domestic", "health") and any(p in it["title"] for p in world_places):
            if scores["world"] >= 3 and scores[best] - scores["world"] <= 4:
                best = "world"
        # 标题命中优先：最高分板块若只有摘要命中、而另一板块有标题命中且分差不大，选标题命中的
        title_hits = {k: sum(1 for kw in SECTION_KW[k] if kw in it["title"]) for k in SECTION_KW}
        if title_hits.get(best, 0) == 0:
            tb = max(title_hits, key=lambda k: title_hits[k])
            if title_hits[tb] > 0 and scores[best] - scores[tb] <= 3:
                best = tb
        it["section"] = best
        it["score"] = item_score(it, best, now) + scores[best] * 0.5
        by_section[best].append(it)

    sections_out = []
    hot_pool = []
    counts = {}
    for key, name in SECTIONS:
        pool = sorted(by_section[key], key=lambda x: -x["score"])
        picked = []
        picked_bg = []
        for it in pool:
            bg = bigrams(it["norm"])
            dup = False
            for pbg, pnorm in picked_bg:
                inter = len(bg & pbg)
                denom = min(len(bg), len(pbg))
                contain = inter / denom if denom else 0
                if contain > 0.5:
                    dup = True
                    break
                if contain > 0.3 and longest_common_substring(it["norm"], pnorm) >= 5:
                    dup = True
                    break
            if dup:
                continue
            picked.append(it)
            picked_bg.append((bg, it["norm"]))
            if len(picked) >= 4:
                break
        counts[key] = len(picked)
        items_out = []
        for it in picked:
            entry = {"title": short_title(it["title"]), "detail": short_detail(it)}
            items_out.append(entry)
            hot_pool.append((it["score"], key, name, entry))
            seen[it["fp"]] = now.strftime("%Y-%m-%d")
        sections_out.append({"key": key, "name": name, "items": items_out})
        log(f"板块 {name}: 候选 {len(pool)} -> 选 {len(picked)}")

    hot_pool.sort(key=lambda x: -x[0])
    hot = []
    for key, name in SECTIONS:
        cands = [h for h in hot_pool if h[1] == key]
        for h in cands[:2]:
            hot.append(h)
    for h in hot_pool:
        if len(hot) >= 16:
            break
        if h not in hot:
            hot.append(h)
    hot.sort(key=lambda x: -x[0])
    hot_out = [{"section": h[2], "title": h[3]["title"], "detail": h[3]["detail"]} for h in hot]

    total = sum(counts.values())
    quality_ok = total >= 15 and all(v >= 2 for v in counts.values()) and len(hot_out) >= 15
    weekday_cn = "星期" + "一二三四五六日"[now.weekday()]
    edition = {
        "date": now.strftime("%Y-%m-%d"),
        "weekday": weekday_cn,
        "sections": sections_out,
        "hot": hot_out,
        "almanac": almanac(now),
        "note": build_notes(now),
        "quote": QUOTES[now.timetuple().tm_yday % len(QUOTES)],
        "meta": {
            "generator": "script",
            "quality": "ok" if quality_ok else "insufficient",
            "counts": counts,
            "total": total,
            "hot": len(hot_out),
            "window": f"{window_start:%Y-%m-%dT%H:%M}+08:00/{now:%Y-%m-%dT%H:%M}+08:00",
            "feeds": [{"name": n, "items": c, "status": s} for n, c, s in feed_stats],
            "filter": stats,
        },
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(edition, f, ensure_ascii=False, indent=2)
    with open(args.seen, "w", encoding="utf-8") as f:
        json.dump({"seen": seen}, f, ensure_ascii=False, indent=2)
    log(f"完成: 总 {total} 条, 爆款 {len(hot_out)}, 质量 {'ok' if quality_ok else 'insufficient'}")
    log(f"板块分布: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
