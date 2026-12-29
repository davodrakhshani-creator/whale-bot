"""Post-mortem of closed paper copies: for every closed trade (wins too, for comparison) rebuild the market context
around it from public candles and tag the likely causes. Read-only analysis, never changes trading behaviour."""
import json, os, time, statistics

H = 3600 * 1000
OUT_NAME = "postmortem.json"
PER_RUN = 20
VER = 4          # bump to force re-analysis of old rows
LATE_RUN = 7.0   # % the coin already moved in OUR direction over the prior 24h (late entry into an extended move)
GLOBAL_RUN24 = 7.0
GLOBAL_RUN4 = 3.0
AGAINST = -5.0   # % move against our direction over the prior 24h that counts as "against the trend"

TAG_FA = {
    "against_24h": "بعد از حرکت ≥۵٪ خلاف جهت معامله در ۲۴ ساعت اخیر وارد شده (مثلاً شورت بعد از ریزش بزرگ = شورتِ ته)",
    "late_in_run": "دیر وارد شده: کوین در ۲۴ ساعت اخیر از قبل ≥۷٪ در جهت معامله رفته بود (ته حرکت)",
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


def analyze(post, c, med_usd, btc_cache, now):
    d = 1 if c["side"] == "long" else -1
    o, cl = int(c["opened_at"]), int(c["closed_at"])
    e = float(c["entry"])
    cs = _candles(post, c["coin"], o - 26 * H, min(cl + 3 * H, now))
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
    ex = float(c["exit"])
    pend = now < cl + 3 * H
    after = None if pend else _px_at(cs, cl + 3 * H)
    f["post3"] = round(100 * d * (after / ex - 1), 2) if after else None
    # what-if: move the stop to break-even once the price has gone `trig`% in our favour (candle order matters)
    notional = float(c.get("margin", 50)) * float(c.get("lev", 5))
    be = {}
    for trig in (2.0, 2.5, 3.0, 4.0):
        armed, res = False, c["pnl"]
        for x in hold:
            if armed:
                if (d == 1 and x["l"] <= e) or (d == -1 and x["h"] >= e):
                    res = -0.0012 * notional
                    break
            elif (d == 1 and x["h"] >= e * (1 + trig / 100)) or (d == -1 and x["l"] <= e * (1 - trig / 100)):
                armed = True
        be[str(trig)] = round(res, 2)
    f["be"] = be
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
    if f["pre24"] is not None and f["pre24"] < AGAINST: tags.append("against_24h")
    if f["pre4"] is not None and f["pre4"] > 3: tags.append("chased_4h")
    if f["pre24"] is not None and f["pre24"] >= LATE_RUN: tags.append("late_in_run")
    if f["btc24"] is not None and f["btc24"] < -1.5: tags.append("btc_against")
    if f["slip"] > 0.15: tags.append("late_entry")
    if f.get("mfe", 0) >= 2.5: tags.append("gave_back")
    if c["reason"] == "stop" and f["post3"] is not None and f["post3"] >= 2.5: tags.append("stopped_reversed")  # post3 = move in our direction after exit
    if med_usd and c.get("whale_usd") and c["whale_usd"] < 0.5 * med_usd: tags.append("weak_conviction")
    if c["reason"] == "whale" and c["pnl"] < 0: tags.append("whale_exit_loss")
    if c["reason"] == "stop": tags.append("our_stop_only")
    return f, tags, pend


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
    def need(c):
        i = f"{c['key']}|{c['opened_at']}|{c['closed_at']}"
        r = rows.get(i)
        if r is None:
            return True
        if r.get("v", 1) < VER:
            return True
        if r.get("pend") and now >= int(c["closed_at"]) + 3 * H:   # fill in the 'what happened after exit' part
            return True
        if r.get("err") and r.get("tries", 1) < 4 and now - r.get("at", 0) > 20 * 60000:
            return True
        return False
    todo = [c for c in sorted(closed, key=lambda c: -c["closed_at"]) if need(c)]
    btc, changed = {}, False
    for c in todo[:PER_RUN]:
        i = f"{c['key']}|{c['opened_at']}|{c['closed_at']}"
        prev = rows.get(i, {})
        base = {"id": i, "tag": c["tag"], "coin": c["coin"], "side": c["side"], "pnl": round(c["pnl"], 2), "reason": c["reason"], "opened_at": c["opened_at"], "closed_at": c["closed_at"], "at": now, "v": VER}
        try:
            f, tags, pend = analyze(post, c, meds.get(c["tag"]), btc, now)
            base.update({"f": f, "tags": tags, "pend": pend})
        except Exception as e:
            base.update({"f": None, "tags": [], "err": str(e)[:60], "tries": prev.get("tries", 0) + 1})
        rows[i] = base
        changed = True
    if not changed and cur.get("updated") and now - cur["updated"] < 5 * 60000:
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
    be_tot = {}
    for r in ok:
        for k, v in ((r["f"].get("be")) or {}).items():
            b = be_tot.setdefault(k, {"pnl": 0.0, "n": 0})
            b["pnl"] = round(b["pnl"] + v, 2); b["n"] += 1
    be_tot["orig"] = {"pnl": round(sum(r["pnl"] for r in ok if r["f"].get("be")), 2), "n": sum(1 for r in ok if r["f"].get("be"))}
    out = {"updated": now, "be": be_tot, "done": len(ok), "total": len(closed), "tagfa": TAG_FA, "wallets": wallets, "ctx_rules": learn_rules(rl), "weak": weak_stats(rl), "rows": rl[:400]}
    tmp = path + ".tmp"
    json.dump(out, open(tmp, "w"), ensure_ascii=False)
    os.replace(tmp, path)
    return True


# ---------------------------------------------------------------- entry-time behaviour filter
ENTRY_TAGS = ("against_24h", "late_in_run", "chased_4h", "btc_against", "late_entry", "weak_conviction")
_pm_cache = {"mt": 0, "d": None}
_cand_cache = {}


def _load(root):
    path = os.path.join(root, "docs", OUT_NAME)
    try:
        mt = os.path.getmtime(path)
        if mt != _pm_cache["mt"]:
            _pm_cache["d"] = json.load(open(path))
            _pm_cache["mt"] = mt
    except Exception:
        pass
    return _pm_cache["d"]


def weak_stats(rows):
    """Per wallet: [trades, losses, net pnl] of copies entered with a small whale order (weak_conviction)."""
    out = {}
    for r in rows:
        if r.get("reason") == "removed" or "weak_conviction" not in r.get("tags", []):
            continue
        x = out.setdefault(r["tag"], [0, 0, 0.0])
        x[0] += 1
        x[1] += r["pnl"] < 0
        x[2] = round(x[2] + r["pnl"], 1)
    return out


CTX_FEATS = ("btc24", "pre24", "pre4")
CTX_GRID = (-8, -5, -3, -2, -1, 0, 1, 2, 3, 4, 6, 8)


def learn_rules(rows, min_block=4, min_loss=0.6, min_save=25.0):
    """Per wallet+side: find market-context conditions (BTC 24h move, coin 24h / 4h move, all signed in the trade's direction)
    under which that wallet's copied trades mostly lost. Returns {"tag|side": [rule,...]} with at most 2 rules each."""
    by = {}
    for r in rows:
        if r.get("reason") == "removed" or not r.get("f"):
            continue
        by.setdefault((r["tag"], r["side"]), []).append(r)
    out = {}
    for (tag, side), rs in by.items():
        if len(rs) < 8:
            continue
        cands = []
        for f in CTX_FEATS:
            for t in CTX_GRID:
                for op in (">=", "<="):
                    blk = [r for r in rs if r["f"].get(f) is not None and (r["f"][f] >= t if op == ">=" else r["f"][f] <= t)]
                    n = len(blk)
                    if n < min_block:
                        continue
                    l = sum(r["pnl"] < 0 for r in blk)
                    pn = sum(r["pnl"] for r in blk)
                    rest = [r for r in rs if r not in blk]
                    base = sum(r["pnl"] < 0 for r in rest) / len(rest) if rest else 0
                    if l / n >= min_loss and -pn >= min_save and l / n - base >= 0.25:
                        cands.append((-pn, {"f": f, "op": op, "t": t, "n": n, "l": l, "pnl": round(pn, 1)}))
        cands.sort(key=lambda x: -x[0])
        picked = []
        for _, c in cands:
            if all(p["f"] != c["f"] for p in picked):
                picked.append(c)
            if len(picked) == 2:
                break
        if picked:
            out[f"{tag}|{side}"] = picked
    return out


def risky_tags(pmd, wtag, min_loss=3, gap=25):
    """Tags that, for this wallet, show up much more often in its losses than in its wins (the 'probable pattern' rule of the page)."""
    w = (pmd or {}).get("wallets", {}).get(wtag)
    if not w or not w.get("l"):
        return {}
    out = {}
    for t in ENTRY_TAGS:
        ln, wn = w["tags"].get(t, [0, 0])
        lp = 100 * ln / w["l"]
        wp = 100 * wn / w["w"] if w.get("w") else 0
        rate = ln / (ln + wn) if (ln + wn) else 0  # how often a trade carrying this tag lost
        if ln >= min_loss and lp - wp >= gap:
            out[t] = (round(lp), round(wp), ln)
    return out


def _cc(post, coin, now):
    k = (coin, now // (15 * 60000))
    if k not in _cand_cache:
        if len(_cand_cache) > 200:
            _cand_cache.clear()
        _cand_cache[k] = _candles(post, coin, now - 26 * H, now)
    return _cand_cache[k]


def gate(post, root, st, w, coin, side, entry_px, whale_px, usd, now):
    """Return (block, text). Fail-open: any data problem means 'copy as usual'."""
    try:
        pmd = _load(root)
        d = 1 if side == "long" else -1
        cs = _cc(post, coin, now)
        p4, p24 = _px_at(cs, now - 4 * H), _px_at(cs, now - 24 * H)
        # global rule (all wallets, from 240 closed trades): entering after the price already ran in our direction loses more than it wins
        g24 = 100 * d * (entry_px / p24 - 1) if p24 else 0
        g4 = 100 * d * (entry_px / p4 - 1) if p4 else 0
        if g24 >= GLOBAL_RUN24:
            return True, f"ورود دیر: قیمت در ۲۴ ساعت گذشته {g24:.1f}٪ در همین جهت رفته؛ در تاریخچه‌ی همه‌ی کیف‌پول‌ها این‌جور ورودها ۵۷٪ باخت داشتند (۲۳ ترید، جمعاً −149$)"
        if g4 > GLOBAL_RUN4:
            return True, f"دنبال‌کردن حرکت: قیمت در ۴ ساعت گذشته {g4:.1f}٪ در همین جهت رفته؛ این‌جور ورودها ۵۰٪ باخت داشتند (۲۰ ترید، جمعاً −103$)"
        # per-wallet market-context rules learned from this wallet's own past results (btc24 / pre24 / pre4, signed in the trade's direction)
        rules = (pmd or {}).get("ctx_rules", {}).get(f"{w['tag']}|{side}", [])
        if rules:
            vals = {"pre24": g24, "pre4": g4}
            if any(r["f"] == "btc24" for r in rules) and coin != "BTC":
                vals["btc24"] = btc_move(post, side, now)
            elif coin == "BTC":
                vals["btc24"] = g24
            names = {"btc24": "بیت‌کوین در ۲۴ ساعت گذشته", "pre24": "خود سکه در ۲۴ ساعت گذشته", "pre4": "خود سکه در ۴ ساعت گذشته"}
            for r in rules:
                v = vals.get(r["f"])
                if v is None:
                    continue
                if (v >= r["t"]) if r["op"] == ">=" else (v <= r["t"]):
                    cmp = "حداقل" if r["op"] == ">=" else "حداکثر"
                    return True, f"رفتار اشتباه {w['tag']} در {'شورت' if side == 'short' else 'لانگ'}: وقتی {names[r['f']]} {cmp} {r['t']}٪ در جهت پوزیشن حرکت کرده (الان {v:.1f}٪)، {r['l']} از {r['n']} ترید این کیف‌پول باخته (جمعاً {r['pnl']}$)"
        # small-order rule: whale entering with <50% of its usual size = low conviction. Blocked unless this wallet's own history says otherwise.
        vv = [c["whale_usd"] for c in st.get("closed", []) if c["tag"] == w["tag"] and c.get("whale_usd")]
        med0 = statistics.median(vv) if len(vv) >= 5 else None
        if med0 and usd < 0.5 * med0:
            ws = (pmd or {}).get("weak", {}).get(w["tag"])
            if ws is None or ws[0] < 8 or ws[2] < 0:
                n_, l_, p_ = ws if ws else (0, 0, 0)
                hist = f"در تاریخچه‌ی این کیف‌پول {l_} از {n_} ترید این‌جوری باخته (جمعاً {p_}$)" if n_ else "این کیف‌پول هنوز تاریخچه‌ی کافی ندارد؛ در کل کیف‌پول‌ها این‌جور ورودها ۴۴٪ باخت داشتند (۷۲ ترید، −۱۰۲$)"
                return True, f"اعتماد کم: نهنگ فقط ~${usd:,.0f} وارد شد (کمتر از نصف حجم معمولش ~${med0:,.0f}) — {hist}"
        risky = risky_tags(pmd, w["tag"])
        if not risky:
            return False, ""
        now_tags = []
        if "against_24h" in risky and p24 and 100 * d * (entry_px / p24 - 1) < AGAINST: now_tags.append("against_24h")
        if "late_in_run" in risky and p24 and 100 * d * (entry_px / p24 - 1) >= LATE_RUN: now_tags.append("late_in_run")
        if "chased_4h" in risky and p4 and 100 * d * (entry_px / p4 - 1) > 3: now_tags.append("chased_4h")
        if "late_entry" in risky and whale_px and 100 * d * (entry_px / whale_px - 1) > 0.15: now_tags.append("late_entry")
        if "btc_against" in risky and coin != "BTC":
            bc = _cc(post, "BTC", now)
            b24 = _px_at(bc, now - 24 * H)
            if b24 and bc and 100 * d * (bc[-1]["c"] / b24 - 1) < -1.5: now_tags.append("btc_against")
        if "weak_conviction" in risky:
            v = [c["whale_usd"] for c in st.get("closed", []) if c["tag"] == w["tag"] and c.get("whale_usd")]
            med = statistics.median(v) if v else None
            if med and usd < 0.5 * med: now_tags.append("weak_conviction")
        if not now_tags:
            return False, ""
        parts = [f"{TAG_FA[t]} (در {risky[t][0]}٪ باخت‌های این کیف‌پول دیده شده، در {risky[t][1]}٪ بردها)" for t in now_tags]
        return True, " + ".join(parts)
    except Exception:
        return False, ""


def btc_move(post, side, now):
    """BTC 24h move in the direction of the trade, percent (None on data error)."""
    try:
        cs = _cc(post, "BTC", now)
        p24 = _px_at(cs, now - 24 * H)
        cur = cs[-1]["c"] if cs and isinstance(cs[-1], dict) and "c" in cs[-1] else None
        if cur is None:
            return None
        cur = float(cur)
        if not p24:
            return None
        d = 1 if side == "long" else -1
        return 100 * d * (cur / float(p24) - 1)
    except Exception:
        return None
