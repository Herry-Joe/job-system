#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""insights.py — 求职作战系统的「判断层」：跟进提醒 / 技能差距 / 周报 / 面试复盘

设计原则
--------
1. 纯标准库、纯函数：每个 build_* 接收 conn 返回数据结构，方便 CLI 与 Web 复用，也方便单测。
2. 只做确定性计算，不做语义猜测。措辞建议是模板化的，具体怎么投递仍由人决定。
3. 时间一律用文本 "YYYY-MM-DD HH:MM:SS"，与 jobs/events 表保持一致，便于字符串比较。

口径说明（重要，别改错了）
--------------------------
- 「状态停留天数」= 该岗位最后一条 event 到今天的天数，而不是录入到今天。
- 「技能差距」不是把所有 missing 加起来：score_jd 的 missing 语义是「JD 没提到我有这个」，
  不等于「岗位要但我不会」。真正的缺口要用 market-skills.json 的词表去 JD 里捞，
  再对照我的画像分三类：have（有且写了）/ write（有料没写）/ learn（真缺）。
"""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

STAGES = ["collected", "evaluated", "applied", "written_test", "interviewing", "offer"]
TERMINALS = {"rejected", "dropped", "offer"}
STATUS_CN = {
    "collected": "已收集",
    "evaluated": "已评估",
    "applied": "已投递",
    "written_test": "笔试",
    "interviewing": "面试中",
    "offer": "Offer",
    "rejected": "已拒绝",
    "dropped": "已放弃",
}

# 状态 → 该状态下「正常应停留多久」，settings.json 缺失时的兜底
DEFAULT_FOLLOWUP_DAYS = {
    "collected": 3,
    "evaluated": 3,
    "applied": 14,
    "written_test": 7,
    "interviewing": 10,
}
DEFAULT_WEEKLY_GOAL = {"collected": 10, "applied": 4}

# 每个状态超期后「该干什么」，文案直接可执行，不写空话
FOLLOWUP_HINT = {
    "collected": "还没评估。跑 match 看差距，不匹配就 dropped，别占着看板",
    "evaluated": "评估完没投。投递窗口比准备时间短，先投再看",
    "applied": "投出去没动静。走官方渠道查进度，或找 HR/内推礼貌问一次",
    "written_test": "笔试完等结果。同时准备面试，别等通知才开始",
    "interviewing": "面完没更新。发感谢信顺带问进度，超过两周基本可判冷处理",
}
FOLLOWUP_HINT_PAST = {
    "collected": "收集后未评估",
    "evaluated": "已评估未投递",
    "applied": "投递后无进展",
    "written_test": "笔试后无音讯",
    "interviewing": "面试后未更新",
}


def alias_hit(alias, text):
    """短英文别名用词边界匹配（防止 'imu' 误命中 'simulink'、'git' 误命中 'digital'）。"""
    a = (alias or "").lower()
    if not a:
        return False
    if a.isascii() and a.isalpha() and len(a) <= 4:
        return re.search(r"\b" + re.escape(a) + r"\b", text) is not None
    return a in text


def _parse_ts(ts):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime((ts or "")[:19], fmt)
        except (ValueError, TypeError):
            continue
    return None


def _days_since(ts):
    dt = _parse_ts(ts)
    if not dt:
        return None
    return max(0, (datetime.now() - dt).days)


def load_settings(path):
    """读取节奏配置；缺字段用兜底值补齐，不因配置缺失而崩。"""
    data = {}
    p = Path(path)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}
    fd = dict(DEFAULT_FOLLOWUP_DAYS)
    fd.update({k: int(v) for k, v in (data.get("followup_days") or {}).items() if str(v).isdigit()})
    goal = dict(DEFAULT_WEEKLY_GOAL)
    goal.update({k: int(v) for k, v in (data.get("weekly_goal") or {}).items() if str(v).isdigit()})
    return {"followup_days": fd, "weekly_goal": goal, "updated": data.get("updated", "")}


def load_market_skills(path):
    p = Path(path)
    if not p.exists():
        return {"skills": [], "updated": ""}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"skills": [], "updated": ""}
    data.setdefault("skills", [])
    return data


# ---------------------------------------------------------------- 跟进提醒

def build_followup(conn, settings=None):
    """列出「该动手了」的岗位。

    返回 {items:[...], overdue_n, due_soon_n, terminal_n}
    items 按超期天数降序；未超期但只剩 1 天的也进来（due_soon），避免临期才看到。
    """
    settings = settings or {"followup_days": dict(DEFAULT_FOLLOWUP_DAYS)}
    limits = settings["followup_days"]
    rows = conn.execute(
        "SELECT id,company,title,status,score,updated_at,created_at FROM jobs"
        " ORDER BY updated_at DESC"
    ).fetchall()

    items = []
    for r in rows:
        job = dict(r)
        if job["status"] in TERMINALS:
            continue
        # 当前状态起点 = 最后一条 event 的时间；没 events 就退回 updated_at
        last = conn.execute(
            "SELECT created_at FROM events WHERE job_id=? ORDER BY created_at DESC, id DESC LIMIT 1",
            (job["id"],),
        ).fetchone()
        since = (last["created_at"] if last else None) or job["updated_at"] or job["created_at"]
        days = _days_since(since)
        if days is None:
            continue
        limit = limits.get(job["status"], 7)
        overdue = days - limit
        if overdue >= 0:
            state = "overdue"
        elif overdue == -1:
            state = "due_soon"
        else:
            continue
        items.append({
            "id": job["id"],
            "company": job["company"],
            "title": job["title"],
            "status": job["status"],
            "status_cn": STATUS_CN.get(job["status"], job["status"]),
            "score": job["score"],
            "days": days,
            "limit": limit,
            "overdue": overdue,
            "state": state,
            "since": since,
            "label": FOLLOWUP_HINT_PAST.get(job["status"], "待推进"),
            "hint": FOLLOWUP_HINT.get(job["status"], ""),
        })
    items.sort(key=lambda x: (-x["overdue"], -x["score"]))
    return {
        "items": items,
        "overdue_n": sum(1 for i in items if i["state"] == "overdue"),
        "due_soon_n": sum(1 for i in items if i["state"] == "due_soon"),
        "limits": limits,
    }


# ---------------------------------------------------------------- 技能差距

def _flatten_my_aliases(profile):
    """把我的技能池展平：{别名小写: 技能名}，用于判断某个市场技能我到底有没有。"""
    out = {}
    for sk in profile.get("skills", []):
        for a in sk.get("aliases", []) or []:
            out[a.lower()] = sk["name"]
    return out


def _read_all(root, rels):
    """读取一组文件的全文（小写），用于找「这段能力我到底有没有落笔」。"""
    chunks = []
    for rel in rels:
        p = Path(root) / rel
        if p.exists():
            try:
                chunks.append(p.read_text(encoding="utf-8"))
            except OSError:
                continue
    return "\n".join(chunks).lower()


def _has_my_skill(market_skill, my_aliases, profile_names):
    """市场技能是否落在我的技能池里：别名有交集，或名字互相包含。"""
    hits = [a for a in market_skill.get("aliases", []) if a.lower() in my_aliases]
    if hits:
        return True, my_aliases[hits[0]]
    name = market_skill["name"].lower()
    for pn in profile_names:
        pl = pn.lower()
        if pl in name or name in pl:
            return True, pn
    return False, ""


def build_gap(conn, profile, market, root, top_n=12):
    """把「JD 真的要、我还没占住」的技能挖出来，按证据强度分四级。

    证据只认「简历主源」和「项目卡」这两份文本，profile.json 里的别名只作匹配用——
    技能清单里写一行不等于会，面试官问「举个例子」时就穿了。

    write：项目卡有素材、简历没写 → 改简历，十分钟见效
    learn：画像里根本没有 → 要学/要练，直接决定投递命中率
    weak ：画像里有声明，但简历和项目卡都没有证据 → 补一条能讲的经历，或从简历删掉
    have ：简历已经写明 → 这块占住了，只做统计
    """
    my_aliases = _flatten_my_aliases(profile)
    profile_names = [sk["name"] for sk in profile.get("skills", [])]
    resume_text = _read_all(root, ["resumes/master/resume-master.md"])
    project_text = _read_all(root, list(profile.get("projects", [])))

    jobs = [dict(r) for r in conn.execute("SELECT id,company,title,tags,jd FROM jobs").fetchall()]
    texts = {j["id"]: " ".join([j["company"], j["title"], j["tags"] or "", j["jd"] or ""]).lower() for j in jobs}

    items = []
    for ms in market.get("skills", []):
        alias_list = [a.lower() for a in ms.get("aliases", [])]
        hit_jobs = [j["id"] for j in jobs if any(alias_hit(a, texts[j["id"]]) for a in alias_list)]
        if not hit_jobs:
            continue
        has, my_name = _has_my_skill(ms, my_aliases, profile_names)
        if not has:
            status = "learn"
        elif any(alias_hit(a, resume_text) for a in alias_list):
            status = "have"
        elif any(alias_hit(a, project_text) for a in alias_list):
            status = "write"
        else:
            status = "weak"
        items.append({
            "name": ms["name"],
            "category": ms.get("category", ""),
            "weight": int(ms.get("weight", 5)),
            "why": ms.get("why", ""),
            "jobs": hit_jobs,
            "freq": len(hit_jobs),
            "status": status,
            "my_skill": my_name,
        })

    raw = [i["freq"] * i["weight"] for i in items] or [1]
    peak = max(raw) or 1
    for i in items:
        i["priority"] = round(100.0 * i["freq"] * i["weight"] / peak, 1)

    # 展示顺序按「行动价值」排：改简历(立即) → 补能力(最该做) → 补证据(防翻车) → 已占住
    order = {"write": 0, "learn": 1, "weak": 2, "have": 3}
    items.sort(key=lambda x: (order[x["status"]], -x["priority"], x["name"]))
    summary = {k: sum(1 for i in items if i["status"] == k) for k in order}

    # 按类别配额取样，别让数量最多的 learn 把 write/weak 全挤出榜单
    write_items = [i for i in items if i["status"] == "write"]
    learn_items = [i for i in items if i["status"] == "learn"]
    weak_items = [i for i in items if i["status"] == "weak"]
    w_quota = min(len(write_items), 5)
    n_quota = min(len(weak_items), 4)
    k_quota = max(3, top_n - w_quota - n_quota)
    focus = write_items[:w_quota] + learn_items[:k_quota] + weak_items[:n_quota]

    return {
        "job_count": len(jobs),
        "items": focus,
        "all": items,
        "summary": summary,
        "market_updated": market.get("updated", ""),
    }


# ---------------------------------------------------------------- 周报

def build_weekly(conn, settings=None, days=7, gap=None):
    """生成 Markdown 周报：本周动作、目标完成度、转化率、待跟进、下周重点。"""
    settings = settings or {"followup_days": dict(DEFAULT_FOLLOWUP_DAYS),
                            "weekly_goal": dict(DEFAULT_WEEKLY_GOAL)}
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

    flows = [dict(r) for r in conn.execute(
        "SELECT job_id,from_status,to_status,created_at FROM events WHERE created_at >= ?",
        (since,),
    ).fetchall()]

    def count_to(status):
        return sum(1 for f in flows if f["to_status"] == status and f["from_status"] != status)

    new_jobs = sum(1 for f in flows if f["from_status"] is None and f["to_status"] == "collected")
    applied = count_to("applied")
    written = count_to("written_test")
    interviewing = count_to("interviewing")
    offers = count_to("offer")
    rejected = count_to("rejected")

    total = conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"]
    interviewing_now = conn.execute(
        "SELECT COUNT(*) c FROM jobs WHERE status IN ('interviewing','offer')").fetchone()["c"]
    applied_now = conn.execute(
        "SELECT COUNT(*) c FROM jobs WHERE status IN ('applied','written_test','interviewing','offer','rejected')"
    ).fetchone()["c"]
    offer_now = conn.execute("SELECT COUNT(*) c FROM jobs WHERE status='offer'").fetchone()["c"]

    goal = settings.get("weekly_goal", {})
    follow = build_followup(conn, settings)

    def bar(done, target):
        if not target:
            return "-"
        pct = min(100, round(100.0 * done / target))
        filled = int(pct / 10)
        return f"{'█' * filled}{'░' * (10 - filled)} {done}/{target}"

    def rate(a, b):
        return f"{100.0 * a / b:.1f}%" if b else "-"

    start = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    end = datetime.now().strftime("%Y-%m-%d")
    L = []
    L.append(f"# 求职周报 · {start} ~ {end}")
    L.append("")
    L.append(f"> 数据源：本地 jobhunter 库（{total} 个岗位 / 近 {days} 天 {len(flows)} 条流转）")
    L.append("")
    L.append("## 一、本周动作")
    L.append("")
    L.append("| 指标 | 本周 | 目标 | 完成度 |")
    L.append("|---|---|---|---|")
    L.append(f"| 新增收集 | {new_jobs} | {goal.get('collected', '-')} | {bar(new_jobs, goal.get('collected'))} |")
    L.append(f"| 完成投递 | {applied} | {goal.get('applied', '-')} | {bar(applied, goal.get('applied'))} |")
    L.append(f"| 进入笔试 | {written} | - | - |")
    L.append(f"| 进入面试 | {interviewing} | - | - |")
    L.append(f"| Offer | {offers} | - | - |")
    L.append(f"| 被拒/放弃 | {rejected} | - | - |")
    L.append("")
    L.append("## 二、累计转化")
    L.append("")
    L.append("| 环节 | 数量 | 转化率 |")
    L.append("|---|---|---|")
    L.append(f"| 收集 → 投递 | {applied_now}/{total} | {rate(applied_now, total)} |")
    L.append(f"| 投递 → 面试 | {interviewing_now}/{applied_now} | {rate(interviewing_now, applied_now)} |")
    L.append(f"| 面试 → Offer | {offer_now}/{interviewing_now} | {rate(offer_now, interviewing_now)} |")
    L.append("")
    L.append(f"## 三、该跟进了（{follow['overdue_n']} 个超期）")
    L.append("")
    if follow["items"]:
        L.append("| 岗位 | 状态 | 停留 | 建议 |")
        L.append("|---|---|---|---|")
        for it in follow["items"][:6]:
            flag = "超期" if it["state"] == "overdue" else "临期"
            L.append(f"| {flag} #{it['id']} {it['company']} · {it['title']} | {it['status_cn']} | "
                     f"{it['days']}天（上限{it['limit']}） | {it['hint']} |")
    elif total == 0:
        L.append("岗位库还是空的，先录几个目标岗位再谈节奏。")
    else:
        L.append("本周没有需要跟进的岗位，节奏保持得不错。")
    L.append("")

    L.append("## 四、下周重点")
    L.append("")
    if gap and gap.get("items"):
        learn = [i for i in gap["items"] if i["status"] == "learn"][:3]
        write = [i for i in gap["items"] if i["status"] == "write"][:2]
        weak = [i for i in gap["items"] if i["status"] == "weak"]
        if write:
            L.append("**先改简历（项目卡有素材、简历没写，十分钟见效）：**")
            for i in write:
                L.append(f"- {i['name']}：{i['freq']} 个岗位提到，「{i['my_skill']}」相关素材已在项目卡里，补进专业技能/项目描述")
            L.append("")
        if learn:
            L.append("**再补能力（JD 高频、画像里确实没有）：**")
            for i in learn:
                L.append(f"- {i['name']}（{i['freq']} 个岗位提到，重要度 {i['weight']}/10）：{i['why']}")
        if weak:
            L.append("")
            L.append(f"**注意：** 另有 {len(weak)} 项（{'、'.join(i['name'] for i in weak[:4])}…）"
                     "技能清单里有声明但没有任何经历支撑，面试官追问例子会穿帮——要么补经历，要么从简历删掉。")
    else:
        L.append("- 岗位库还没有 JD 数据，先录几个目标岗位，差距分析才有料。")
    if follow["overdue_n"]:
        L.append("")
        L.append(f"**清账：** 先把 {follow['overdue_n']} 个超期岗位处理掉（投/挂/降级），别让看板变成收藏夹。")
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------- 面试复盘

def add_interview(conn, job_id=None, company="", title="", round_name="", at="", mode="",
                  questions="", answers="", rating=0, result="pending"):
    conn.execute(
        "INSERT INTO interviews (job_id,company,title,round,at,mode,questions,answers,rating,result,created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (job_id, company, title, round_name, at, mode, questions, answers,
         int(rating or 0), result or "pending", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    conn.commit()
    return conn.execute("SELECT last_insert_rowid() id").fetchone()["id"]


def list_interviews(conn, job_id=None, limit=50):
    sql = "SELECT * FROM interviews"
    params = []
    if job_id:
        sql += " WHERE job_id = ?"
        params.append(job_id)
    sql += " ORDER BY COALESCE(NULLIF(at,''), created_at) DESC, id DESC LIMIT ?"
    params.append(limit)
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    for r in rows:
        r["question_list"] = [q.strip() for q in (r.get("questions") or "").splitlines() if q.strip()]
        r["result_cn"] = {"pending": "等结果", "pass": "通过", "fail": "未通过"}.get(r.get("result"), r.get("result"))
    return rows


def interview_stats(conn):
    """把所有面试问过的题做一次频次聚合，看出哪些题在反复考。"""
    rows = list_interviews(conn, limit=500)
    counter = {}
    for r in rows:
        for q in r["question_list"]:
            key = re.sub(r"\s+", "", q.lower())[:40]
            if not key:
                continue
            counter.setdefault(key, {"q": q, "n": 0})
            counter[key]["n"] += 1
    top = sorted(counter.values(), key=lambda x: -x["n"])
    ratings = [r["rating"] for r in rows if r.get("rating")]
    return {
        "total": len(rows),
        "pending": sum(1 for r in rows if r.get("result") == "pending"),
        "passed": sum(1 for r in rows if r.get("result") == "pass"),
        "avg_rating": round(sum(ratings) / len(ratings), 1) if ratings else None,
        "top_questions": [t for t in top if t["n"] >= 2][:10],
        "recent": rows[:5],
    }
