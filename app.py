#!/usr/bin/env python3
"""商家咨询自动整理 demo：表单 -> 分类 -> 表格(CSV) -> 提醒 -> 每日汇总。

零依赖（Python 3.9+ 标准库）。分类默认用本地关键词规则跑通全流程；
配置环境变量 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL 后可切换为大模型分类
（OpenAI 兼容接口），失败自动回退到规则分类。真实交付时把 CSV 换成
飞书/腾讯表格 API、把 print 提醒换成飞书/微信机器人 webhook 即可，
核心流水线不变。
"""
import argparse
import csv
import json
import os
import sys
import urllib.request
from collections import Counter
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

BASE = Path(__file__).parent
TABLE = BASE / "consultations.csv"
FIELDS = ["时间", "姓名", "电话", "咨询内容", "方便时间", "分类", "跟进建议", "已跟进"]

# 分类规则：(分类, 关键词, 跟进建议)
RULES = [
    ("想预约", ["预约", "报名", "约", "订", "留位", "排课", "试听", "体验课"],
     "优先回复：确认预约时间并留联系方式，今天内回访"),
    ("问价", ["多少钱", "价格", "价", "费用", "收费", "优惠", "折扣", "便宜", "元"],
     "发价目表+当前优惠，问清需求再报价，别只回一个数字"),
    ("问时间", ["几点", "时间", "营业", "开门", "关门", "周末", "几点开", "几点关"],
     "回营业/上课时间，顺带问想约哪天，把问时间转成预约"),
]
DEFAULT = ("其他", "人工看一眼再回，常见问题可补进客服知识库")


def classify_by_rules(text: str):
    for cat, keys, advice in RULES:
        if any(k in text for k in keys):
            return cat, advice
    return DEFAULT


def classify_by_llm(text: str):
    """可选：OpenAI 兼容接口分类。无 key 或失败时抛异常，由调用方回退。"""
    key = os.environ["LLM_API_KEY"]
    base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    prompt = (
        "把商家咨询分到四类之一：问价/问时间/想预约/其他，"
        "并给一句跟进建议。只输出 JSON：{\"分类\":\"...\",\"跟进建议\":\"...\"}\n咨询："
        + text
    )
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
        }).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        content = json.load(r)["choices"][0]["message"]["content"]
    data = json.loads(content[content.index("{"):content.rindex("}") + 1])
    cat = data["分类"] if data["分类"] in ("问价", "问时间", "想预约", "其他") else "其他"
    return cat, data.get("跟进建议") or DEFAULT[1]


def classify(text: str):
    if os.environ.get("LLM_API_KEY"):
        try:
            return classify_by_llm(text)
        except Exception as e:  # 回退规则，保证流水线不断
            print(f"[提醒] LLM 分类失败（{e}），已回退规则分类", file=sys.stderr)
    return classify_by_rules(text)


def add_consultation(name, phone, content, when=""):
    cat, advice = classify(content)
    row = {
        "时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "姓名": name, "电话": phone, "咨询内容": content,
        "方便时间": when, "分类": cat, "跟进建议": advice, "已跟进": "否",
    }
    new = not TABLE.exists()
    with TABLE.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
    # 提醒：真实交付换成飞书/企业微信机器人 webhook
    print(f"[新咨询提醒] {row['时间']} {name}（{cat}）：{content} -> {advice}")
    return row


def daily_summary(day=None):
    day = day or datetime.now().strftime("%Y-%m-%d")
    if not TABLE.exists():
        print(f"{day} 还没有任何咨询记录"); return
    rows = [r for r in csv.DictReader(TABLE.open(encoding="utf-8-sig"))
            if r["时间"].startswith(day)]
    counts = Counter(r["分类"] for r in rows)
    pending = [r for r in rows if r["已跟进"] != "是"]
    print(f"=== {day} 咨询汇总 ===")
    print(f"新增咨询：{len(rows)} 条")
    for cat in ("想预约", "问价", "问时间", "其他"):
        print(f"  {cat}：{counts.get(cat, 0)} 条")
    print(f"未跟进：{len(pending)} 条")
    for r in pending:
        print(f"  - {r['姓名']} {r['电话']}（{r['分类']}）{r['咨询内容']}")


FORM_HTML = """<!doctype html><meta charset="utf-8"><title>咨询表单 demo</title>
<h2>商家咨询表单（demo）</h2>
<form method="post" action="/submit">
<p>姓名 <input name="name" required></p>
<p>电话 <input name="phone" required></p>
<p>咨询内容 <input name="content" size="50" required></p>
<p>方便时间 <input name="when"></p>
<button>提交</button></form>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._send(FORM_HTML)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        data = parse_qs(self.rfile.read(length).decode())
        row = add_consultation(data.get("name", [""])[0], data.get("phone", [""])[0],
                               data.get("content", [""])[0], data.get("when", [""])[0])
        self._send(f"<meta charset='utf-8'><p>已收到！分类：{row['分类']}</p>"
                   f"<p>跟进建议：{row['跟进建议']}</p><a href='/'>再填一条</a>")

    def _send(self, html):
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser(description="商家咨询自动整理 demo")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="用10条假数据跑通全流程并出汇总")
    s = sub.add_parser("serve", help="启动网页表单")
    s.add_argument("--port", type=int, default=8765)
    sub.add_parser("summary", help="打印今日汇总")
    a = sub.add_parser("add", help="手动加一条咨询")
    a.add_argument("name"); a.add_argument("phone"); a.add_argument("content")
    a.add_argument("--when", default="")
    args = ap.parse_args()

    if args.cmd == "demo":
        fake = json.loads((BASE / "fake_data.json").read_text(encoding="utf-8"))
        for item in fake:
            add_consultation(item["姓名"], item["电话"], item["咨询内容"], item.get("方便时间", ""))
        print()
        daily_summary()
        print(f"\n表格已写入：{TABLE}")
    elif args.cmd == "serve":
        print(f"表单地址：http://127.0.0.1:{args.port} （Ctrl+C 停止）")
        HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
    elif args.cmd == "summary":
        daily_summary()
    elif args.cmd == "add":
        add_consultation(args.name, args.phone, args.content, args.when)


if __name__ == "__main__":
    main()
