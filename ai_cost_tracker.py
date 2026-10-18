#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI 花费 & Token 仪表盘生成器
读取 Cherry Studio 的 ai_usage_record 表 → 生成交互式 HTML 仪表盘

用法:
    python ai_cost_tracker.py               # 生成静态 HTML
    python ai_cost_tracker.py --serve       # 启动本地服务器(支持页面内刷新)
    python ai_cost_tracker.py --serve --port 8888  # 指定端口

数据源: ~/AppData/Roaming/CherryStudio/Data/cherrystudio.sqlite
"""

import sqlite3
import json
import os
import sys
import webbrowser
from datetime import datetime, timedelta
from collections import defaultdict

# Windows 控制台输出中文用 GBK，避免 cmd 窗口乱码
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            if _stream and _stream.isatty():
                _stream.reconfigure(encoding="gbk", errors="replace")
        except Exception:
            pass

# ── 配置 ──
DEFAULT_PORT = 8765
SHOW_DAYS_DEFAULT = 30

# 美元→人民币汇率(约,仅供参考,可用 --rate 覆盖)
USD_CNY_RATE = 7.2

# 厂商颜色(未知厂商自动回退 OTHER_COLOR)
PROVIDER_COLORS = {
    "deepseek": "#4F6CF7",
    "Silicon": "#10B981",
    "Bailian": "#F59E0B",
    "CherryAI": "#EC4899",
    "openai": "#10A37F",
    "anthropic": "#D97757",
    "google": "#4285F4",
    "gemini": "#4285F4",
    "qwen": "#6A4EFF",
    "zhipu": "#3B82F6",
    "moonshot": "#111827",
    "ollama": "#111827",
    "azure": "#0078D4",
}
OTHER_COLOR = "#6B7280"


def detect_db_path():
    """自动探测 Cherry Studio 数据库文件位置。
    找不到时返回首个候选路径(可能不存在,会在读取时报错提示)。
    """
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        candidates = [
            os.path.join(os.environ.get("APPDATA", home),
                         "CherryStudio", "Data", "cherrystudio.sqlite"),
            os.path.join(home, "AppData", "Roaming",
                         "CherryStudio", "Data", "cherrystudio.sqlite"),
        ]
    elif sys.platform == "darwin":
        candidates = [
            os.path.join(home, "Library", "Application Support",
                         "CherryStudio", "Data", "cherrystudio.sqlite"),
        ]
    else:
        candidates = [
            os.path.join(os.environ.get("XDG_CONFIG_HOME",
                                        os.path.join(home, ".config")),
                         "CherryStudio", "Data", "cherrystudio.sqlite"),
            os.path.join(home, ".config", "CherryStudio",
                         "Data", "cherrystudio.sqlite"),
        ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return candidates[0]


# 运行时由 apply_args() 根据 --db / --out / --official / --rate 参数覆盖
DB_PATH = detect_db_path()
OUTPUT_DIR = os.path.join(os.getcwd(), "ai-cost-dashboard")
OFFICIAL_CSV = None   # DeepSeek 官方导出的 cost CSV(文件或目录),由 --official 指定


def apply_args(argv=None):
    """解析命令行参数并更新全局配置。
       --db <path>       指定 Cherry Studio 数据库(sqlite)文件
       --out <dir>       指定输出目录(默认当前目录下的 ai-cost-dashboard)
       --official <path> 指定 DeepSeek 官方导出的 cost-*.csv(文件,或含它的目录),
                         金额以官方实际扣费(CNY)为准
       --rate <n>        指定美元→人民币汇率(默认 7.2,仅用于官方未覆盖的模型)
    """
    global DB_PATH, OUTPUT_DIR, USD_CNY_RATE, OFFICIAL_CSV
    args = argv if argv is not None else sys.argv
    for i, a in enumerate(args):
        if a == "--db" and i + 1 < len(args):
            DB_PATH = args[i + 1]
        elif a == "--out" and i + 1 < len(args):
            OUTPUT_DIR = args[i + 1]
        elif a == "--official" and i + 1 < len(args):
            OFFICIAL_CSV = args[i + 1]
        elif a == "--rate" and i + 1 < len(args):
            try:
                USD_CNY_RATE = float(args[i + 1])
            except ValueError:
                pass


# ── 工具 ──
def cny(cost_usd):
    """美元→人民币"""
    return round(cost_usd * USD_CNY_RATE, 4)


# ── 数据读取 ──
def read_data(db_path):
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"数据库不存在: {db_path}")
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT provider_name, model_name, total_tokens, cost, created_at
            FROM ai_usage_record
            WHERE provider_name IS NOT NULL
            ORDER BY created_at ASC
        """)
        rows = cur.fetchall()
    finally:
        conn.close()   # 查询异常时也要释放连接(否则数据库文件被占用)
    records = []
    for row in rows:
        provider, model, tokens, cost, ts_ms = row
        if not ts_ms:
            continue
        dt = datetime.fromtimestamp(ts_ms / 1000)
        records.append({
            "provider": provider or "其他",
            "model": model or "未知模型",
            "tokens": tokens or 0,
            "cost": cost or 0.0,
            "cost_cny": cny(cost or 0.0),  # 本地估算的人民币金额(可被官方数据校准覆盖)
            "date": dt.strftime("%Y-%m-%d"),
            "month": dt.strftime("%Y-%m"),
            "datetime": dt,   # 完整时间对象，用于小时/峰谷分析
        })
    return records


# ── 官方数据校准(DeepSeek 导出的 cost CSV,以实际扣费为准) ──
def norm(name):
    """模型名归一化:对齐官方与本地库命名(deepseek-v4-flash == DeepSeek V4 Flash)。"""
    return str(name).lower().replace(".", "").replace(" ", "-")


# 官方模型名 → 仪表盘显示名
OFFICIAL_MODEL_DISPLAY = {
    "deepseek-v4-flash": "DeepSeek V4 Flash",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
}


def read_official_cost(path):
    """读取 DeepSeek 官方导出的 cost-*.csv,返回 {(day, model_norm): cny}。
    path 可以是 cost-*.csv 文件,或包含它的目录(目录时自动取最新一份)。
    """
    import csv
    import glob
    if os.path.isdir(path):
        files = glob.glob(os.path.join(path, "cost-*.csv"))
        if not files:
            raise FileNotFoundError(f"在 {path} 目录未找到 cost-*.csv")
        path = max(files, key=os.path.getmtime)  # 取最新导出
    official = {}
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            day = (r.get("start_time_iso") or "")[:10]
            model = norm(r.get("model", ""))
            if day and model and r.get("cost"):
                official[(day, model)] = official.get((day, model), 0.0) + float(r["cost"])
    return official


def apply_official_calibration(records, official_map):
    """用官方每日×模型实际扣费(CNY)校准本地记录金额。
    官方每天每模型一个总额,按 token 占比分摊到该天该模型的每条记录;
    官方未覆盖的模型(如其他厂商)保留本地估算;
    官方有但本地缺失的日期会补占位记录,保证金额完整。
    """
    if not official_map:
        return records
    groups = defaultdict(list)
    for r in records:
        groups[(r["date"], norm(r["model"]))].append(r)
    for (day, model), rs in groups.items():
        total_cny = official_map.get((day, model))
        if total_cny is None:
            continue  # 官方未覆盖,保留本地估算
        total_tokens = sum(r["tokens"] for r in rs)
        if total_tokens > 0:
            for r in rs:
                r["cost_cny"] = total_cny * r["tokens"] / total_tokens
        else:
            share = total_cny / len(rs)
            for r in rs:
                r["cost_cny"] = share
    # 官方有、本地缺失的(天×模型) → 补占位记录(金额为准,不影响 token 统计)
    existing = set(groups.keys())
    for (day, model), total_cny in official_map.items():
        if (day, model) in existing:
            continue
        records.append({
            "provider": "deepseek" if model.startswith("deepseek") else model,
            "model": OFFICIAL_MODEL_DISPLAY.get(model, model),
            "tokens": 0,
            "cost": 0.0,
            "cost_cny": total_cny,
            "date": day,
            "month": day[:7],
            "datetime": datetime.strptime(day, "%Y-%m-%d"),
        })
    records.sort(key=lambda r: r["date"])
    return records


def load_official_map():
    """加载官方 cost CSV 为 {(day, model): cny};无 --official 或读取失败时返回空 dict。"""
    if not OFFICIAL_CSV:
        return {}
    try:
        official = read_official_cost(OFFICIAL_CSV)
        print(f"  [校准] 已加载官方账单: {len(official)} 条 每日×模型 实际花费(CNY)")
        return official
    except Exception as e:
        print(f"  [校准] 跳过(无法读取官方账单): {e}")
        return {}


# ── 数据聚合 ──
def aggregate_data(records):
    if not records:
        return {"empty": True}

    today_str = datetime.now().strftime("%Y-%m-%d")
    month_str = datetime.now().strftime("%Y-%m")

    total_cost = sum(r["cost_cny"] for r in records)   # 金额统一为 CNY(可被官方数据校准)
    total_tokens = sum(r["tokens"] for r in records)
    total_calls = len(records)

    today_cost = sum(r["cost_cny"] for r in records if r["date"] == today_str)
    today_tokens = sum(r["tokens"] for r in records if r["date"] == today_str)
    today_calls = sum(1 for r in records if r["date"] == today_str)

    month_cost = sum(r["cost_cny"] for r in records if r["month"] == month_str)
    month_tokens = sum(r["tokens"] for r in records if r["month"] == month_str)

    data_start = records[0]["date"]
    data_end = records[-1]["date"]

    stats = {
        "todayCost": round(today_cost, 4),
        "todayCny": round(today_cost, 4),
        "todayTokens": today_tokens,
        "todayCalls": today_calls,
        "monthCost": round(month_cost, 4),
        "monthCny": round(month_cost, 4),
        "monthTokens": month_tokens,
        "totalCost": round(total_cost, 4),
        "totalCny": round(total_cost, 4),
        "totalTokens": total_tokens,
        "totalCalls": total_calls,
        "dataStart": data_start,
        "dataEnd": data_end,
    }

    # 按小时聚合(峰谷分析:0-23点,本地时间)
    hourly = defaultdict(lambda: {"cost": 0.0, "tokens": 0, "calls": 0})
    for r in records:
        h = r["datetime"].hour
        hb = hourly[h]
        hb["cost"] += r["cost_cny"]
        hb["tokens"] += r["tokens"]
        hb["calls"] += 1

    hourly_list = []
    for h in range(24):
        c = hourly[h]["cost"]
        t = hourly[h]["tokens"]
        n = hourly[h]["calls"]
        per_m = (c / t * 1_000_000) if t else 0.0   # c 已是 CNY
        hourly_list.append({
            "hour": h,
            "cost": round(c, 4),
            "cny": round(c, 4),
            "tokens": t,
            "calls": n,
            "perM": round(per_m, 4),   # ¥/百万token(有效单价)
        })

    # 最贵的单次调用(用于新维度卡片)
    if records:
        top = max(records, key=lambda r: r["cost_cny"])
        top_call = {
            "cost": round(top["cost_cny"], 4),
            "cny": round(top["cost_cny"], 4),
            "calls": top.get("calls", 1),
            "model": top["model"],
            "provider": top["provider"],
            "date": top["date"],
        }
    else:
        top_call = {"cost": 0, "cny": 0, "calls": 0, "model": "-", "provider": "-", "date": "-"}

    # 平均每次花费
    avg_per_call = round(total_cost / total_calls, 6) if total_calls else 0.0

    # 按日+厂商
    daily_raw = defaultdict(lambda: defaultdict(lambda: {"cost": 0.0, "tokens": 0, "calls": 0}))
    all_providers = sorted(set(r["provider"] for r in records))
    for r in records:
        d = daily_raw[r["date"]]
        p = d[r["provider"]]
        p["cost"] += r["cost_cny"]
        p["tokens"] += r["tokens"]
        p["calls"] += 1

    daily = []
    for date_str in sorted(daily_raw.keys()):
        day_data = {"date": date_str}
        for prov in all_providers:
            day_data[prov] = {
                "cost": round(daily_raw[date_str][prov]["cost"], 4),
                "tokens": daily_raw[date_str][prov]["tokens"],
                "calls": daily_raw[date_str][prov]["calls"],
            }
        daily.append(day_data)

    # 按模型
    model_raw = defaultdict(lambda: {"cost": 0.0, "tokens": 0, "calls": 0, "provider": ""})
    for r in records:
        m = model_raw[r["model"]]
        m["cost"] += r["cost_cny"]
        m["tokens"] += r["tokens"]
        m["calls"] += 1
        m["provider"] = r["provider"]

    models = sorted(
        [{"model": k, "provider": v["provider"], "calls": v["calls"],
          "tokens": v["tokens"], "cost": round(v["cost"], 4),
          "cny": round(v["cost"], 4)}
         for k, v in model_raw.items()],
        key=lambda x: x["cost"], reverse=True
    )[:15]

    # 按厂商
    provider_raw = defaultdict(lambda: {"cost": 0.0, "tokens": 0, "calls": 0})
    for r in records:
        p = provider_raw[r["provider"]]
        p["cost"] += r["cost_cny"]
        p["tokens"] += r["tokens"]
        p["calls"] += 1

    providers = sorted(
        [{"name": k, "cost": round(v["cost"], 4), "cny": round(v["cost"], 4),
          "tokens": v["tokens"], "calls": v["calls"],
          "color": PROVIDER_COLORS.get(k, OTHER_COLOR)}
         for k, v in provider_raw.items()],
        key=lambda x: x["cost"], reverse=True
    )

    stats["avgPerCall"] = round(avg_per_call, 4)  # 平均每次花费(¥)
    stats["topCall"] = top_call

    return {
        "stats": stats,
        "daily": daily,
        "models": models,
        "providers": providers,
        "allProviders": all_providers,
        "hourly": hourly_list,
    }


# ── HTML 模板 ──
def build_html(data, server_mode=False):
    stats = data["stats"]
    daily = data["daily"]
    models = data["models"]
    providers = data["providers"]
    all_providers = data["allProviders"]
    hourly = data.get("hourly", [])
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    daily_json = json.dumps(daily, ensure_ascii=False)
    models_json = json.dumps(models, ensure_ascii=False)
    providers_json = json.dumps(providers, ensure_ascii=False)
    all_providers_json = json.dumps(all_providers, ensure_ascii=False)
    stats_json = json.dumps(stats, ensure_ascii=False)
    hourly_json = json.dumps(hourly, ensure_ascii=False)

    color_map = {p["name"]: p["color"] for p in providers}
    color_map_json = json.dumps(color_map, ensure_ascii=False)

    rate_json = json.dumps(USD_CNY_RATE)

    # 表格行
    table_rows = ""
    for p in providers:
        avg_tokens = p["tokens"] // p["calls"] if p["calls"] else 0
        avg_cost = round(p["cost"] / p["calls"], 6) if p["calls"] else 0
        table_rows += f"""        <tr>
          <td><span class="color-dot" style="background:{p["color"]}"></span>{p["name"]}</td>
          <td style="text-align:right">{p["calls"]:,}</td>
          <td style="text-align:right">{p["tokens"]:,}</td>
          <td style="text-align:right">¥{p["cny"]}</td>
          <td style="text-align:right">{avg_tokens:,}</td>
          <td style="text-align:right">¥{avg_cost}</td>
        </tr>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AI 花费 & Token 仪表盘</title>
<script src="chartjs.min.js"></script>
<style>
  :root {{
    --bg: #f0f2f5;
    --card-bg: #fff;
    --text: #1a1a2e;
    --text-secondary: #6b7280;
    --text-tertiary: #9ca3af;
    --border: #d1d5db;
    --shadow: rgba(0,0,0,.08);
    --header-bg: linear-gradient(135deg, #1a1a2e, #16213e, #0f3460);
    --header-text: #fff;
    --hover-bg: #f9fafb;
    --table-border: #e5e7eb;
    --table-row-border: #f3f4f6;
    --btn-bg: #fff;
    --btn-hover: #4f6cf7;
  }}
  .dark {{
    --bg: #0f172a;
    --card-bg: #1e293b;
    --text: #e2e8f0;
    --text-secondary: #94a3b8;
    --text-tertiary: #64748b;
    --border: #334155;
    --shadow: rgba(0,0,0,.3);
    --header-bg: linear-gradient(135deg, #0f172a, #1e293b, #334155);
    --header-text: #e2e8f0;
    --hover-bg: #334155;
    --table-border: #334155;
    --table-row-border: #1e293b;
    --btn-bg: #334155;
    --btn-hover: #60a5fa;
  }}
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  body {{
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
    background:var(--bg); color:var(--text); padding:24px;
    transition:background .3s,color .3s;
  }}
  .container {{ max-width:1400px; margin:0 auto; }}

  /* 头部 */
  .header {{
    text-align:center; margin-bottom:28px; padding:28px 24px 20px;
    background:var(--header-bg); border-radius:16px; color:var(--header-text);
    position:relative;
  }}
  .header h1 {{ font-size:26px; letter-spacing:1px; }}
  .header h1 span {{ color:#60a5fa; }}
  .header .sub {{ font-size:13px; opacity:.7; margin-top:4px; }}
  .header-actions {{
    position:absolute; top:16px; right:20px; display:flex; gap:8px; align-items:center;
  }}
  .header-actions .live-dot {{
    width:8px; height:8px; border-radius:50%; background:#22c55e;
    animation:pulse 2s infinite; display:none;
  }}
  @keyframes pulse {{ 0%,100%{{opacity:1}} 50%{{opacity:.3}} }}
  .header-actions .icon-btn {{
    background:rgba(255,255,255,.15); border:none; color:#fff; cursor:pointer;
    width:32px; height:32px; border-radius:8px; font-size:16px;
    display:flex; align-items:center; justify-content:center;
    transition:background .2s;
  }}
  .header-actions .icon-btn:hover {{ background:rgba(255,255,255,.3); }}
  .header-actions .refresh-btn {{
    background:rgba(255,255,255,.15); border:none; color:#fff; cursor:pointer;
    padding:6px 12px; border-radius:8px; font-size:12px;
    display:none; align-items:center; gap:4px; transition:background .2s;
  }}
  .header-actions .refresh-btn:hover {{ background:rgba(255,255,255,.3); }}
  .header-actions .refresh-btn.spinning svg {{ animation:spin .8s linear infinite; }}
  @keyframes spin {{ to{{transform:rotate(360deg)}} }}

  /* 卡片 */
  .cards {{
    display:grid; grid-template-columns:repeat(4,1fr); gap:16px; margin-bottom:24px;
  }}
  .card {{
    background:var(--card-bg); border-radius:12px; padding:20px 16px;
    box-shadow:0 1px 3px var(--shadow); cursor:pointer;
    transition:transform .2s,box-shadow .2s;
  }}
  .card:hover {{ transform:translateY(-3px); box-shadow:0 6px 16px var(--shadow); }}
  .card .label {{ font-size:13px; color:var(--text-secondary); margin-bottom:6px; display:flex; align-items:center; gap:4px; }}
  .card .value {{ font-size:26px; font-weight:700; }}
  .card .value.gold {{ color:#f59e0b; }}
  .card .value.blue {{ color:#4f6cf7; }}
  .card .value.green {{ color:#10b981; }}
  .card .value.pink {{ color:#ec4899; }}
  .card .value.purple {{ color:#8b5cf6; }}
  .card .value.red {{ color:#ef4444; }}
  .card .sub {{ font-size:12px; color:var(--text-tertiary); margin-top:4px; }}
  .card .sub .change {{ display:inline-block; transition:all .3s; }}

  /* 控制栏 */
  .controls {{
    display:flex; align-items:center; gap:8px; margin-bottom:20px; flex-wrap:wrap;
  }}
  .controls .label {{ font-size:14px; color:var(--text-secondary); font-weight:500; }}
  .btn {{
    padding:6px 16px; border-radius:8px; border:1px solid var(--border);
    background:var(--btn-bg); color:var(--text); cursor:pointer; font-size:13px;
    transition:all .2s;
  }}
  .btn:hover {{ border-color:var(--btn-hover); color:var(--btn-hover); }}
  .btn.active {{ background:var(--btn-hover); color:#fff; border-color:var(--btn-hover); }}

  /* 图表 */
  .grid-2 {{
    display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:16px;
  }}
  .chart-card {{
    background:var(--card-bg); border-radius:12px; padding:20px;
    box-shadow:0 1px 3px var(--shadow);
  }}
  .chart-card h3 {{ font-size:15px; color:var(--text-secondary); margin-bottom:12px; }}
  .chart-card .chart-wrap {{ position:relative; height:280px; }}
  .chart-card.full {{ grid-column:1 / -1; }}

  /* 表格 */
  table {{ width:100%; border-collapse:collapse; font-size:14px; }}
  th {{ text-align:left; padding:10px 12px; color:var(--text-secondary); font-weight:600;
        border-bottom:2px solid var(--table-border); }}
  td {{ padding:10px 12px; border-bottom:1px solid var(--table-row-border); }}
  tr:hover td {{ background:var(--hover-bg); }}
  .color-dot {{ display:inline-block; width:10px; height:10px; border-radius:50%; margin-right:6px; }}
  .rate-note {{ font-size:12px; color:var(--text-tertiary); text-align:right; margin-top:8px; }}

  /* 空状态 */
  .empty-state {{ text-align:center; padding:80px 20px; color:var(--text-tertiary); }}
  .empty-state .icon {{ font-size:48px; margin-bottom:16px; }}

  /* 回到顶部 */
  .back-top {{
    position:fixed; bottom:30px; right:30px; width:42px; height:42px;
    border-radius:50%; background:var(--card-bg); color:var(--text);
    border:1px solid var(--border); cursor:pointer; font-size:18px;
    display:none; align-items:center; justify-content:center;
    box-shadow:0 2px 8px var(--shadow); transition:all .2s; z-index:100;
  }}
  .back-top:hover {{ transform:translateY(-2px); }}

  @media (max-width:900px) {{
    .cards {{ grid-template-columns:repeat(2,1fr); }}
    .grid-2 {{ grid-template-columns:1fr; }}
  }}
  @media (max-width:500px) {{
    .cards {{ grid-template-columns:1fr; }}
    body {{ padding:12px; }}
    .header h1 {{ font-size:20px; }}
  }}
</style>
</head>
<body>
<div class="container">

  <!-- 头部 -->
  <div class="header">
    <div class="header-actions">
      <span class="live-dot" id="liveDot"></span>
      <button class="refresh-btn" id="refreshBtn" onclick="refreshData()">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M1 4v6h6M23 20v-6h-6"/><path d="M20.49 9A9 9 0 005.64 5.64L1 10m22 4l-4.64 4.36A9 9 0 013.51 15"/></svg>
        刷新
      </button>
      <button class="icon-btn" onclick="toggleDark()" title="切换夜间模式">🌙</button>
    </div>
    <h1>🤖 AI 花费 &<span> Token</span> 仪表盘</h1>
    <div class="sub">
      数据范围 {stats["dataStart"]} ~ {stats["dataEnd"]}
      &nbsp;·&nbsp; {generated_at}
      &nbsp;·&nbsp; {stats["totalCalls"]} 条记录
      &nbsp;·&nbsp; <span id="serverStatus">静态模式</span>
    </div>
  </div>

  <!-- 摘要卡片 -->
  <div class="cards">
    <div class="card" onclick="document.querySelector('.btn[data-days=\\'0\\']').click()">
      <div class="label">💰 今日花费</div>
      <div class="value gold"><span id="val1">¥{stats["todayCny"]}</span></div>
      <div class="sub">{stats["todayCalls"]} 次 · <span id="sub1">{stats["todayTokens"]:,}</span> tokens</div>
    </div>
    <div class="card" onclick="document.querySelector('.btn[data-days=\\'0\\']').click()">
      <div class="label">📊 今日 Tokens</div>
      <div class="value blue"><span id="val2">{stats["todayTokens"]:,}</span></div>
      <div class="sub">{stats["todayCalls"]} 次调用</div>
    </div>
    <div class="card" onclick="document.querySelector('.btn[data-days=\\'30\\']').click()">
      <div class="label">📅 本月花费</div>
      <div class="value green"><span id="val3">¥{stats["monthCny"]}</span></div>
      <div class="sub"><span id="sub3">{stats["monthTokens"]:,}</span> tokens</div>
    </div>
    <div class="card" onclick="document.querySelector('.btn[data-days=\\'0\\']').click()">
      <div class="label">🏷️ 累计总计</div>
      <div class="value pink"><span id="val4">¥{stats["totalCny"]}</span></div>
      <div class="sub"><span id="sub4">{stats["totalTokens"]:,}</span> tokens · {stats["totalCalls"]} 次</div>
    </div>
    <div class="card">
      <div class="label">🧾 平均每次花费</div>
      <div class="value purple"><span id="val5">¥{stats.get("avgPerCall", 0)}</span></div>
      <div class="sub">总花费 ÷ 总调用次数</div>
    </div>
    <div class="card">
      <div class="label">🔥 最贵单次调用</div>
      <div class="value red"><span id="val6">¥{stats["topCall"]["cny"]}</span></div>
      <div class="sub">{stats["topCall"]["model"]} · {stats["topCall"]["date"]}</div>
    </div>
  </div>

  <!-- 时间选择 -->
  <div class="controls">
    <span class="label">📅 显示范围：</span>
    <button class="btn" data-days="7">7 天</button>
    <button class="btn" data-days="14">14 天</button>
    <button class="btn active" data-days="30">30 天</button>
    <button class="btn" data-days="90">90 天</button>
    <button class="btn" data-days="0">全部</button>
  </div>

  <!-- 峰谷小时分析(新) -->
  <div class="chart-card full" style="margin-bottom:16px">
    <h3>⏰ 峰谷小时分析 — 各时段实测单价(¥/百万token) &nbsp; <small style="color:var(--text-tertiary)">高峰期间调用更贵,低谷更便宜</small></h3>
    <div class="chart-wrap" style="height:260px"><canvas id="hourlyPriceChart"></canvas></div>
  </div>

  <!-- 图表 -->
  <div class="grid-2">
    <div class="chart-card">
      <h3>📈 每日花费趋势</h3>
      <div class="chart-wrap"><canvas id="dailyCostChart"></canvas></div>
    </div>
    <div class="chart-card">
      <h3>🥧 各厂商花费占比</h3>
      <div class="chart-wrap"><canvas id="providerCostChart"></canvas></div>
    </div>
    <div class="chart-card">
      <h3>📊 每日 Token 消耗</h3>
      <div class="chart-wrap"><canvas id="dailyTokenChart"></canvas></div>
    </div>
    <div class="chart-card">
      <h3>🥧 各厂商 Token 占比</h3>
      <div class="chart-wrap"><canvas id="providerTokenChart"></canvas></div>
    </div>
  </div>

  <!-- 模型排行 -->
  <div class="chart-card full" style="margin-bottom:16px">
    <h3>🏆 模型使用排行 (按花费 Top 15)</h3>
    <div class="chart-wrap" style="height:360px"><canvas id="modelRankChart"></canvas></div>
  </div>

  <!-- 厂商明细表 -->
  <div class="chart-card">
    <h3>📋 各厂商明细</h3>
    <div style="overflow-x:auto">
    <table>
      <thead><tr>
        <th>厂商</th><th style="text-align:right">调用次数</th>
        <th style="text-align:right">总 Tokens</th><th style="text-align:right">总花费</th>
        <th style="text-align:right">均 Token/次</th><th style="text-align:right">均花费/次</th>
      </tr></thead>
      <tbody>
{table_rows}
      </tbody>
    </table>
    </div>
    <div class="rate-note">* DeepSeek 模型金额为官方实际扣费(CNY)；其他模型为本地估算(1 USD ≈ ¥{USD_CNY_RATE})</div>
  </div>

  <div style="text-align:center;margin:40px 0 20px;font-size:12px;color:var(--text-tertiary)">
    数据来源于 Cherry Studio 本地数据库 · 重新运行脚本或启动服务端刷新
  </div>
</div>

<button class="back-top" id="backTop" onclick="window.scrollTo({{top:0,behavior:'smooth'}})" title="回到顶部">↑</button>

<script>
// ── 配置 ──
const USD_CNY = {rate_json};
const isServerMode = {str(server_mode).lower()};
const SHOW_DAYS = {SHOW_DAYS_DEFAULT};

// ── 数据 ──
const STATIC_DATA = {{
  stats: {stats_json},
  daily: {daily_json},
  models: {models_json},
  providers: {providers_json},
  allProviders: {all_providers_json},
  providerColors: {color_map_json},
  hourly: {hourly_json},
}};

let DATA = STATIC_DATA;
let charts = {{}};

// ── 货币格式化 ──
function fmtCny(usd) {{ return '¥' + (safeNum(usd) * USD_CNY).toFixed(4); }}   // 悬停提示用4位
function fmtCnyShort(usd) {{ return '¥' + (safeNum(usd) * USD_CNY).toFixed(2); }} // 坐标轴用2位

// ── 数值安全格式化(防止 NaN/undefined 显示异常) ──
function safeNum(v, def) {{ return (typeof v === 'number' && !isNaN(v)) ? v : (def !== undefined ? def : 0); }}
function fmtCnySafe(v) {{ const n = safeNum(v); return '¥' + (n * USD_CNY).toFixed(4); }}

// ── 服务端模式 ──
async function fetchLiveData() {{
  // 加 8 秒超时,防止服务端卡住时按钮无限转圈
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 8000);
  try {{
    const res = await fetch('/api/data', {{ signal: ctrl.signal }});
    clearTimeout(timer);
    if (!res.ok) throw new Error('Server error');
    const j = await res.json();
    if (!j || !j.stats) throw new Error('Empty data');
    DATA = j;
    return true;
  }} catch(e) {{
    clearTimeout(timer);
    return false;
  }}
}}

async function refreshData() {{
  const btn = document.getElementById('refreshBtn');
  const ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M1 4v6h6M23 20v-6h-6"/><path d="M20.49 9A9 9 0 005.64 5.64L1 10m22 4l-4.64 4.36A9 9 0 013.51 15"/></svg>';
  btn.classList.add('spinning');
  btn.innerHTML = ICON + ' 刷新中...';
  try {{
    const ok = await fetchLiveData();
    if (ok) {{
      updateDashboard();
      btn.innerHTML = ICON + ' 已刷新';
    }} else {{
      btn.innerHTML = '⚠️ 服务端无响应(' + String(safeNum(DATA.stats ? DATA.stats.totalCalls : 0) ? '仍在旧数据' : '') + '显示旧数据)';
    }}
    setTimeout(() => {{ btn.innerHTML = ICON + ' 刷新'; }}, 1500);
  }} finally {{
    // 无论成功失败都必须停止转圈!
    btn.classList.remove('spinning');
  }}
}}

function updateDashboard() {{
  // 数据缺失时用安全值,绝不显示 NaN
  const s = DATA.stats || SafeStats();
  const f = (id, val, isMoney) => {{
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = isMoney ? fmtCnySafe(safeNum(val)) : safeNum(val, 0).toLocaleString();
  }};
  f('val1', s.todayCost, true);
  f('val2', s.todayTokens, false);
  f('val3', s.monthCost, true);
  f('val4', s.totalCost, true);
  f('sub1', s.todayTokens, false);
  f('sub3', s.monthTokens, false);
  f('sub4', s.totalTokens, false);

  // 新维度: 平均每次花费(已经是¥,直接用), 最贵单次(用人民币字段)
  const el5 = document.getElementById('val5');
  if (el5) el5.textContent = '¥' + safeNum(s.avgPerCall).toFixed(4);
  const el6 = document.getElementById('val6');
  if (el6) {{ const tc = s.topCall || {{}}; el6.textContent = '¥' + safeNum(tc.cny).toFixed(4); }}
  const el6sub = document.querySelector('.card:nth-child(6) .sub');
  if (el6sub) {{ const tc = s.topCall || {{}}; el6sub.textContent = (tc.model || '未知') + ' · ' + (tc.date || ''); }}

  // 重建图表(使用当前选中的天数)
  const activeBtn = document.querySelector('.btn.active');
  const days = activeBtn ? parseInt(activeBtn.dataset.days) : SHOW_DAYS;
  buildCharts(days);
}}

function SafeStats() {{ return {{ todayCost:0, todayTokens:0, todayCalls:0, monthCost:0, monthTokens:0, totalCost:0, totalTokens:0, totalCalls:0, avgPerCall:0, topCall:{{}} }}; }}

// ── 服务端模式下获取实时数据 ──
if (isServerMode) {{
  document.getElementById('liveDot').style.display = 'inline-block';
  document.getElementById('refreshBtn').style.display = 'inline-flex';
  document.getElementById('serverStatus').textContent = '🟢 实时模式';
  // 自动每 60 秒刷新
  setInterval(refreshData, 60000);
}}

// ── 黑暗模式 ──
function toggleDark() {{
  document.body.classList.toggle('dark');
  const isDark = document.body.classList.contains('dark');
  localStorage.setItem('theme', isDark ? 'dark' : 'light');
  document.querySelector('.icon-btn[onclick*=\\'toggleDark\\']').textContent = isDark ? '☀️' : '🌙';
}}

// 初始化主题
if (localStorage.getItem('theme') === 'dark' ||
    (!localStorage.getItem('theme') && window.matchMedia('(prefers-color-scheme:dark)').matches)) {{
  document.body.classList.add('dark');
  document.querySelector('.icon-btn[onclick*=\\'toggleDark\\']').textContent = '☀️';
}}

// ── 图表工具 ──
function filterDaily(days) {{
  if (days === 0) return DATA.daily;
  const cutoff = new Date();
  cutoff.setDate(cutoff.getDate() - days);
  return DATA.daily.filter(d => new Date(d.date) >= cutoff);
}}

function getProviderDatasets(daily, field) {{
  const colors = ['#4F6CF7','#10B981','#F59E0B','#EC4899','#8B5CF6','#EF4444','#6B7280'];
  return DATA.allProviders.map((prov, i) => ({{
    label: prov,
    data: daily.map(d => d[prov] ? d[prov][field] : 0),
    backgroundColor: DATA.providerColors[prov] || colors[i % colors.length],
    borderColor: DATA.providerColors[prov] || colors[i % colors.length],
    borderWidth: field === 'cost' ? 2 : 0,
    fill: field !== 'cost',
    tension: 0.3,
    pointRadius: field === 'cost' ? 2 : 0,
  }}));
}}

// ── 图表绘制 ──
function buildCharts(days) {{
  const daily = filterDaily(days);
  const labels = daily.map(d => d.date.slice(5));
  const pcData = DATA.providers;

  // 1. 每日花费
  if (charts.dailyCost) charts.dailyCost.destroy();
  charts.dailyCost = new Chart(document.getElementById('dailyCostChart'), {{
    type: 'line',
    data: {{ labels, datasets: getProviderDatasets(daily, 'cost') }},
    options: {{
      responsive:true, maintainAspectRatio:false,
      animation:{{ duration:800 }},
      interaction:{{ intersect:false, mode:'index' }},
      plugins:{{
        legend:{{ position:'top', labels:{{ boxWidth:12, padding:12 }} }},
        tooltip:{{ callbacks:{{ label: ctx => ctx.dataset.label + ': ' + fmtCny(ctx.parsed.y) }} }}
      }},
      scales:{{
        x:{{ grid:{{ display:false }} }},
        y:{{ beginAtZero:true, ticks:{{ callback: v => fmtCny(v) }} }}
      }}
    }}
  }});

  // 2. 厂商花费占比
  if (charts.providerCost) charts.providerCost.destroy();
  charts.providerCost = new Chart(document.getElementById('providerCostChart'), {{
    type: 'doughnut',
    data:{{ labels:pcData.map(p=>p.name), datasets:[{{ data:pcData.map(p=>p.cost), backgroundColor:pcData.map(p=>p.color), borderWidth:0 }}] }},
    options:{{
      responsive:true, maintainAspectRatio:false,
      animation:{{ duration:800 }},
      plugins:{{
        legend:{{ position:'right', labels:{{ boxWidth:12, padding:10 }} }},
        tooltip:{{ callbacks:{{ label: ctx => {{ const t=ctx.dataset.data.reduce((a,b)=>a+b,0); const p=((ctx.parsed/t)*100).toFixed(1); return ctx.label + ': ' + fmtCny(ctx.parsed) + ' (' + p + '%)'; }} }} }}
      }}
    }}
  }});

  // 3. 每日 Token
  if (charts.dailyToken) charts.dailyToken.destroy();
  charts.dailyToken = new Chart(document.getElementById('dailyTokenChart'), {{
    type: 'bar',
    data:{{ labels, datasets:getProviderDatasets(daily,'tokens') }},
    options:{{
      responsive:true, maintainAspectRatio:false,
      animation:{{ duration:800 }},
      interaction:{{ intersect:false, mode:'index' }},
      plugins:{{ legend:{{ position:'top', labels:{{ boxWidth:12, padding:12 }} }}, tooltip:{{ callbacks:{{ label: ctx => ctx.dataset.label + ': ' + ctx.parsed.y.toLocaleString() + ' tokens' }} }} }},
      scales:{{ x:{{ stacked:true, grid:{{ display:false }} }}, y:{{ stacked:true, beginAtZero:true, ticks:{{ callback: v => v.toLocaleString() }} }} }}
    }}
  }});

  // 4. 厂商 Token 占比
  if (charts.providerToken) charts.providerToken.destroy();
  charts.providerToken = new Chart(document.getElementById('providerTokenChart'), {{
    type: 'doughnut',
    data:{{ labels:pcData.map(p=>p.name), datasets:[{{ data:pcData.map(p=>p.tokens), backgroundColor:pcData.map(p=>p.color), borderWidth:0 }}] }},
    options:{{
      responsive:true, maintainAspectRatio:false,
      animation:{{ duration:800 }},
      plugins:{{ legend:{{ position:'right', labels:{{ boxWidth:12, padding:10 }} }}, tooltip:{{ callbacks:{{ label: ctx => {{ const t=ctx.dataset.data.reduce((a,b)=>a+b,0); const p=((ctx.parsed/t)*100).toFixed(1); return ctx.label + ': ' + ctx.parsed.toLocaleString() + ' (' + p + '%)'; }} }} }} }}
    }}
  }});

  // 5. 模型排行
  if (charts.modelRank) charts.modelRank.destroy();
  const mLabels = DATA.models.map(m=>m.model).reverse();
  const mCosts = DATA.models.map(m=>m.cost).reverse();
  const mTokens = DATA.models.map(m=>m.tokens).reverse();
  const mCalls = DATA.models.map(m=>m.calls).reverse();
  const mProviders = DATA.models.map(m=>m.provider).reverse();
  const mColors = mProviders.map(p => DATA.providerColors[p] || '#6B7280');

  charts.modelRank = new Chart(document.getElementById('modelRankChart'), {{
    type: 'bar',
    data:{{ labels:mLabels, datasets:[
      {{ label:'花费 (¥)', data:mCosts, backgroundColor:mColors, borderColor:mColors, borderWidth:1, yAxisID:'y' }},
      {{ label:'调用次数', data:mCalls, backgroundColor:'rgba(79,108,247,0.15)', borderColor:'rgba(79,108,247,0.5)', borderWidth:1, yAxisID:'y1' }}
    ] }},
    options:{{
      responsive:true, maintainAspectRatio:false,
      indexAxis:'y', animation:{{ duration:800 }},
      interaction:{{ intersect:false, mode:'index' }},
      plugins:{{ legend:{{ position:'top', labels:{{ boxWidth:12, padding:12 }} }}, tooltip:{{ callbacks:{{
        label: ctx => ctx.dataset.label==='花费 (¥)' ? fmtCny(ctx.parsed.x) : ctx.parsed.x + ' 次',
        afterLabel: ctx => {{ const idx=ctx.dataIndex; return 'Tokens: ' + mTokens[idx].toLocaleString() + '\\n厂商: ' + mProviders[idx]; }}
      }} }} }},
      scales:{{
        x:{{ beginAtZero:true, ticks:{{ callback: v => fmtCny(v) }} }},
        x1:{{ position:'top', ticks:{{ callback: v => v + '次' }}, grid:{{ display:false }} }},
        y:{{ grid:{{ display:false }} }}
      }}
    }}
  }});

  // 6. 峰谷小时单价分析(按小时 ¥/百万token, 红色=高峰 黄色=普通 绿色=低谷)
  if (charts.hourlyPrice) charts.hourlyPrice.destroy();
  const hv = DATA.hourly || [];
  const hLabels = Array.from({{length:24}}, (_,i) => i + '时');
  const hVals = hLabels.map((_,i) => {{
    const h = hv.find(x => x.hour === i);
    return h ? (h.perM || 0) : 0;
  }});
  const hMax = Math.max(...hVals, 0.0001);
  const hColors = hVals.map(v => {{
    if (v <= 0) return 'rgba(148,163,184,0.35)';
    const r = v / hMax;
    if (r >= 0.75) return '#EF4444';   // 高峰
    if (r >= 0.45) return '#F59E0B';   // 普通
    return '#22C55E';                  // 低谷
  }});
  charts.hourlyPrice = new Chart(document.getElementById('hourlyPriceChart'), {{
    type: 'bar',
    data: {{
      labels: hLabels,
      datasets: [{{
        label: '¥/百万token',
        data: hVals,
        backgroundColor: hColors,
        borderRadius: 4,
      }}]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      animation: {{ duration: 800 }},
      plugins: {{
        legend: {{ position: 'top', labels: {{ boxWidth: 12, padding: 12 }} }},
        tooltip: {{
          callbacks: {{
            label: ctx => '单价: ' + fmtCnyShort(ctx.parsed.y) + '/百万token',
            afterLabel: ctx => {{
              const h = hv.find(x => x.hour === ctx.dataIndex);
              if (!h) return '';
              return '花费: ' + fmtCnySafe(h.cost) + '\\nTokens: ' + (h.tokens||0).toLocaleString() + '\\n调用: ' + (h.calls||0) + ' 次' + (h.calls ? ('\\n费用/次: ' + fmtCnySafe(h.cost/h.calls)) : '');
            }}
          }}
        }}
      }},
      scales: {{
        x: {{ grid: {{ display:false }}, title: {{ display:true, text: '时段(小时)' }} }},
        y: {{ beginAtZero: true, ticks: {{ callback: v => fmtCnyShort(v) }} }}
      }}
    }}
  }});
}}

// ── 时间切换 ──
document.querySelectorAll('.btn[data-days]').forEach(btn => {{
  btn.addEventListener('click', () => {{
    document.querySelectorAll('.btn[data-days]').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    buildCharts(parseInt(btn.dataset.days));
  }});
}});

// ── 回到顶部 ──
window.addEventListener('scroll', () => {{
  document.getElementById('backTop').style.display = window.scrollY > 400 ? 'flex' : 'none';
}});

// ── 数字动画 ──
function animateValue(el, target, duration=800) {{
  if (!el || el.dataset.animated) return;
  el.dataset.animated = 'true';
  const isNum = !isNaN(parseFloat(target.replace(/[^0-9,.-]/g,'')));
  if (!isNum) return;
  const start = 0;
  const end = parseFloat(target.replace(/[^0-9.-]/g,''));
  const prefix = target.includes('¥') ? '¥' : '';
  const fmt = target.includes('¥')
    ? (v) => v.toFixed(2)   // 金额保留 2 位小数,避免 <1 元被整数化显示为 0
    : (v) => Math.floor(v).toLocaleString();
  const stepTime = Math.floor(duration / 60);
  let current = start;
  const increment = end / 60;
  const timer = setInterval(() => {{
    current += increment;
    if (current >= end) {{ clearInterval(timer); current = end; }}
    el.textContent = prefix + fmt(current);
  }}, stepTime);
}}

document.addEventListener('DOMContentLoaded', () => {{
  setTimeout(() => {{
    ['val1','val2','val3','val4','sub1','sub3','sub4'].forEach(id => {{
      const el = document.getElementById(id);
      if (el) animateValue(el, el.textContent);
    }});
  }}, 300);
}});

// ── 初始渲染 ──
buildCharts(SHOW_DAYS);
</script>
</body>
</html>"""


# ── 写入 HTML 文件 ──
def ensure_chartjs():
    """确保输出目录有本地 Chart.js(优先从脚本所在目录复制,避免依赖 CDN)。"""
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "chartjs.min.js")
    dst = os.path.join(OUTPUT_DIR, "chartjs.min.js")
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    if not os.path.exists(dst) and os.path.exists(src):
        try:
            with open(src, "rb") as f:
                data = f.read()
            with open(dst, "wb") as f:
                f.write(data)
        except OSError:
            pass


def write_html(data, server_mode=False):
    ensure_chartjs()
    html = build_html(data, server_mode)
    out_file = os.path.join(OUTPUT_DIR, "dashboard.html")
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(out_file, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[OK] 仪表盘已生成: {out_file}")
    print(f"   数据范围: {data['stats']['dataStart']} ~ {data['stats']['dataEnd']}")
    print(f"   总记录: {data['stats']['totalCalls']} 条")
    cny_val = data['stats']['totalCny']
    print(f"   总花费: CNY {cny_val}")
    print(f"   总 Tokens: {data['stats']['totalTokens']:,}")


# ── 服务器模式 ──
def serve_mode():
    """启动本地 HTTP 服务器，支持页面内刷新"""
    from http.server import HTTPServer, BaseHTTPRequestHandler

    # 单实例保障：清理残留的旧实例(旧进程不退干净是"老是出问题"的主因)
    import subprocess
    _my_pid = os.getpid()
    try:
        _out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*ai_cost_tracker.py --serve*' } | Select-Object -ExpandProperty ProcessId"],
            capture_output=True, text=True, timeout=15)
        for _line in _out.stdout.splitlines():
            _line = _line.strip()
            if _line.isdigit() and int(_line) != _my_pid:
                subprocess.run(["taskkill", "/F", "/PID", _line],
                               capture_output=True)
                print(f"  [清理] 已结束旧实例 PID {_line}")
    except Exception as e:
        print(f"  [清理] 跳过旧实例清理: {e}")

    ensure_chartjs()
    official_map = load_official_map()   # 官方账单(可选),供启动与 /api/data 共用
    records = read_data(DB_PATH)
    records = apply_official_calibration(records, official_map)
    data = aggregate_data(records)

    # 先生成 HTML（server_mode=True）
    html_content = build_html(data, server_mode=True)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/data":
                # 实时读取数据库
                try:
                    records = read_data(DB_PATH)
                    records = apply_official_calibration(records, official_map)
                    data = aggregate_data(records)
                    resp = json.dumps(data, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(resp)
                except Exception as e:
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}).encode("utf-8"))
            elif self.path in ("/chartjs.min.js", "/chartjs.umd.min.js"):
                # 本地 Chart.js（国内不需要翻墙访问 CDN）
                chart_path = os.path.join(OUTPUT_DIR, "chartjs.min.js")
                try:
                    with open(chart_path, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/javascript; charset=utf-8")
                    self.send_header("Cache-Control", "max-age=3600")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(data)
                except Exception as e:
                    self.send_response(404)
                    self.end_headers()
            elif self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(html_content.encode("utf-8"))
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):
            # 注意: 不能用 args[0..2] 定长取值——log_error 等路径只传 2 个参数,
            # 取 args[2] 会 IndexError 打断请求处理。标准写法是 format % args。
            try:
                print(f"  [SERVER] {format % args}")
            except Exception:
                print(f"  [SERVER] {format}")

    port = DEFAULT_PORT
    # 解析 --port 参数
    if "--port" in sys.argv:
        idx = sys.argv.index("--port")
        if idx + 1 < len(sys.argv):
            try:
                port = int(sys.argv[idx + 1])
            except ValueError:
                pass

    # 端口自适应：若 8765 被残留进程占用，自动换到下一个空闲端口
    # （解决"双击后闪退打不开"——旧进程没退干净导致绑定失败）
    server = None
    for p in range(port, port + 20):
        try:
            server = HTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if server is None:
        print("[ERROR] 端口 {}-{} 全部被占用，请先关闭旧服务再启动".format(port, port + 20))
        return
    url = f"http://127.0.0.1:{port}"

    print(f"\n{'='*50}")
    print(f"  >> 实时仪表盘已启动!")
    print(f"  >> {url}")
    print(f"  >> 页面内刷新按钮可用")
    print(f"  >> 自动每 60 秒刷新")
    print(f"  >> Ctrl+C 停止服务")
    print(f"{'='*50}\n")

    # 自动打开浏览器 —— 用后台线程，绝不阻塞服务启动!
    # (否则 webbrowser.open 等浏览器返回能拖几十秒，页面首屏白等 -> 刷新一直转圈)
    import threading
    threading.Thread(target=lambda: webbrowser.open(url), daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[INFO] 服务已停止")
        server.server_close()


# ── 主入口 ──
def main():
    apply_args()   # 解析 --db / --out / --rate,更新全局配置
    if "--serve" in sys.argv:
        serve_mode()
        return

    try:
        print("[INFO] 读取数据...")
        records = read_data(DB_PATH)
        print(f"   共 {len(records)} 条记录")

        # 用官方账单校准金额(可选,--official)
        records = apply_official_calibration(records, load_official_map())

        print("[INFO] 聚合数据...")
        data = aggregate_data(records)
        if data.get("empty"):
            print("[ERROR] 数据库中没有有效记录")
            return

        print("[INFO] 生成仪表盘...")
        write_html(data, server_mode=False)

        # 启动服务端提示
        print(f"\n[INFO] 提示: 加 --serve 参数可启动实时模式(支持页面内刷新)")
        print(f"   python ai_cost_tracker.py --serve")

    except FileNotFoundError as e:
        print(f"[ERROR] {e}")
        print("   请确认 Cherry Studio 数据库路径是否正确")
    except Exception as e:
        print(f"[ERROR] 出错: {e}")
        raise


if __name__ == "__main__":
    main()