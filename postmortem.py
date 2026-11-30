"""Post-mortem of closed paper copies: for every closed trade (wins too, for comparison) rebuild the market context
around it from public candles and tag the likely causes. Read-only analysis, never changes trading behaviour."""
import json, os, time, statistics

H = 3600 * 1000
OUT_NAME = "postmortem.json"
PER_RUN = 8

TAG_FA = {
    "against_24h": "خلاف روند ۲۴ساعته‌ی کوین وارد شده (چاقو در حال افتادن)",
    "chased_4h": "بعد از حرکت بزرگِ ۴ساعت اخیر وارد شده (دنبال حرکت دویده)",
    "btc_against": "بیت‌کوین ۲۴ساعت اخیر خلاف جهت معامله می‌رفت",
    "late_entry": "ورود ما از قیمت نهنگ بدتر بود (تأخیر/لغزش)",
    "gave_back": "قیمت اول ≥۲.۵٪ به نفع معامله رفت (در باخت‌ها یعنی سود رو پس داد)",
    "stopped_reversed": "استاپ خورد و بعدش قیمت به نفع معامله برگشت",
    "weak_conviction": "حجم نهنگ از معمول خودش کمتر بود (اعتماد کم)",
    "whale_exit_loss": "خود نهنگ با ضرر بست؛ یعنی تحلیل خودش غلط بود",
    "our_stop_only": "ما استاپ خوردیم ولی نهنگ پوزیشن رو نگه داشت",
}


def _px_at(candles, t):
    last = None
    for c in candles:
        if c["t"] <= t:
            last = float(c["c"])
        else:
            break
    return last


def _candles(post, coin, start, end):
    a = post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "15m", "startTime": int(start), "endTime": int(end)}})
    return [{"t": int(x["t"]), "o": float(x["o"]), "h": float(x["h"]), "l": float(x["l"]), "c": float(x["c"])} for x in a]


def analyze(post, c, med_usd, btc_cache):
    d = 1 if c["side"] == "long" else -1
    o, cl = int(c["opened_at"]), int(c["closed_at"])
    e = float(c["entry"])
    cs = _candles(post, c["coin"], o - 26 * H, min(cl + 3 * H, int(time.time() * 1000)))
    if len(cs) < 8:
        raise ValueError("no candles")
    p4, p24 = _px_at(cs, o - 4 * H), _px_at(cs, o - 24 * H)
    f = {}
    f["pre4"] = round(100 * d * (e / p4 - 1), 2) if p4 else None
    f["pre24"] = round(100 * d * (e / p24 - 1), 2) if p24 else None
    hold = [x for x in cs if o <= x["t"] <= cl]
    if hold:
        hi, lo = max(x["h"] for x in hold), min(x["l"] for x in hold)
        f["mfe"] = round(100 * (max(0, (hi / e - 1)) if d == 1 else max(0, (1 - lo / e))), 2)
        f["mae"] = round(100 * (max(0, (1 - lo / e)) if d == 1 else max(0, (hi / e - 1))), 2)
    after = _px_at(cs, cl + 3 * H)
    ex = float(c["exit"])
    f["post3"] = round(100 * d * (after / ex - 1), 2) if after else None
    wp = float(c.get("whale_px") or e)
    f["slip"] = round(100 * d * (e / wp - 1), 3)
    if c["coin"] != "BTC":
        bk = (o // H)
        if bk not in btc_cache:
            bc = _candles(post, "BTC", o - 26 * H, o)
            b24 = _px_at(bc, o - 24 * H)
            bn = bc[-1]["c"] if bc else None
            btc_cache[bk] = (100 * (bn / b24 - 1)) if b24 and bn else None
        b = btc_cache[bk]
        f["btc24"] = round(d * b, 2) if b is not None else None
    else:
        f["btc24"] = None
    tags = []
    if f["pre24"] is not None and f["pre24"] < -3: tags.append("against_24h")
    if f["pre4"] is not None and f["pre4"] > 3: tags.append("chased_4h")
    if f["btc24"] is not None and f["btc24"] < -1.5: tags.append("btc_against")
    if f["slip"] > 0.15: tags.append("late_entry")
    if f.get("mfe", 0) >= 2.5: tags.append("gave_back")
    if c["reason"] == "stop" and f["post3"] is not None and f["post3"] >= 2.5: tags.append("stopped_reversed")  # post3 = move in our direction after exit
    if med_usd and c.get("whale_usd") and c["whale_usd"] < 0.5 * med_usd: tags.append("weak_conviction")
    if c["reason"] == "whale" and c["pnl"] < 0: tags.append("whale_exit_loss")
    if c["reason"] == "stop": tags.append("our_stop_only")
    return f, tags


def run(post, st, root, now):
    path = os.path.join(root, "docs", OUT_NAME)
    try:
        cur = json.load(open(path))
    except Exception:
        cur = {"rows": []}
    rows = {r["id"]: r for r in cur.get("rows", [])}
    closed = st.get("closed", [])
    meds = {}
    for t in {c["tag"] for c in closed}:
        v = [c["whale_usd"] for c in closed if c["tag"] == t and c.get("whale_usd")]
        meds[t] = statistics.median(v) if v else None
    todo = [c for c in sorted(closed, key=lambda c: -c["closed_at"]) if f"{c['key']}|{c['opened_at']}|{c['closed_at']}" not in rows
            and now - int(c["closed_at"]) > 3 * H]   # need 3h after exit for the 'after' check
    btc, changed = {}, False
    for c in todo[:PER_RUN]:
        i = f"{c['key']}|{c['opened_at']}|{c['closed_at']}"
        base = {"id": i, "tag": c["tag"], "coin": c["coin"], "side": c["side"], "pnl": round(c["pnl"], 2), "reason": c["reason"], "opened_at": c["opened_at"], "closed_at": c["closed_at"]}
        try:
            f, tags = analyze(post, c, meds.get(c["tag"]), btc)
            base.update({"f": f, "tags": tags})
        except Exception as e:
            base.update({"f": None, "tags": [], "err": str(e)[:60]})
        rows[i] = base
        changed = True
    if not changed and cur.get("updated") and now - cur["updated"] < H:
        return False
    rl = sorted(rows.values(), key=lambda r: -r["closed_at"])
    ok = [r for r in rl if r.get("f")]
    wallets = {}
    for r in ok:
        w = wallets.setdefault(r["tag"], {"n": 0, "l": 0, "w": 0, "pnl": 0.0, "tags": {}})
        w["n"] += 1; w["pnl"] = round(w["pnl"] + r["pnl"], 2)
        loss = r["pnl"] < 0
        w["l" if loss else "w"] += 1
        for t in r["tags"]:
            x = w["tags"].setdefault(t, [0, 0])
            x[0 if loss else 1] += 1
    out = {"updated": now, "done": len(ok), "total": len(closed), "tagfa": TAG_FA, "wallets": wallets, "rows": rl[:400]}
    tmp = path + ".tmp"
    json.dump(out, open(tmp, "w"), ensure_ascii=False)
    os.replace(tmp, path)
    return True
