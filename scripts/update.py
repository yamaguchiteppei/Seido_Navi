"""毎日1回、公式ページを読みに行き、台帳の金額と突き合わせる。
結果は data/status.json（確認結果）, corpus.json（検索用の本文）, news.json, grants.json に入る。

判定:
  ok          公式ページに金額・条件の文字列がそのまま載っていた
  changed     載っていなかった → サイトは金額と条件を隠し、公式ページへ案内する
  gone        ページがなくなっていた（404/410）→ 同上
  unreachable 今回は読めなかった → 前回の確認日を維持（30日続くとサイト側で隠れる）
AIに金額を書き換えさせることはしない。読み取れないものは「不明」として扱う。
"""
import datetime as dt, email.utils, io, json, pathlib, re, sys, time, unicodedata, urllib.parse
ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
JST = dt.timezone(dt.timedelta(hours=9))
UA = "seido-navi-bot/1.0 (public benefit information checker; once a day)"
MAX_BYTES = 25_000_000

def norm(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or "")).replace("〜", "~").replace("～", "~")

def num(s):
    return int(s.replace(",", ""))

def html_text(raw):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw, "html.parser")
    for t in soup(["script", "style", "noscript", "nav", "header", "footer", "form"]):
        t.decompose()
    return (soup.find("main") or soup.body or soup).get_text("\n")

def pdf_text(raw):
    from pypdf import PdfReader
    return "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(raw)).pages[:150])

def to_text(raw, ctype):
    return pdf_text(raw) if raw[:5] == b"%PDF-" or "pdf" in ctype else html_text(raw)

def get(url, tries=3):
    """(状態, 本文bytes, content-type)"""
    import requests
    for i in range(tries):
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "ja"}, timeout=60)
            if r.status_code in (404, 410):
                return "gone", b"", ""
            if r.ok and len(r.content) <= MAX_BYTES:
                return "ok", r.content, r.headers.get("content-type", "").lower()
        except requests.RequestException as e:
            print("  再試行", url, type(e).__name__)
        time.sleep(4 * (i + 1))
    return "unreachable", b"", ""

def judge(p, text, prev):
    """公式ページの本文と台帳を比べる。(state, vals, 理由)"""
    t = norm(text)
    if len(t) < 80:
        return "unreachable", prev.get("vals", {}), "本文を読み取れない"
    missing = [e for e in p["evidence"] if norm(e) not in t]
    vals = dict(prev.get("vals") or {k: v["v"] for k, v in p["vars"].items()})
    for k, v in p["vars"].items():
        m = re.search(v["re"], t)
        if not m:
            missing.append(f"金額{k}")
            continue
        old, new = num(vals.get(k, v["v"])), num(m.group(1))
        # 毎年の物価改定は数％。大きく違う値は読み違いの可能性があるので採用しない
        if abs(new - old) > old * 0.12:
            missing.append(f"金額{k}が大きく変化: {old}→{new}")
        else:
            vals[k] = f"{new:,}"
    return ("changed" if missing else "ok"), vals, "、".join(missing)

def chunks(text, size=220, limit=40):
    lines = [re.sub(r"[ \t\u3000]+", " ", unicodedata.normalize("NFKC", l)).strip() for l in text.split("\n")]
    out, buf = [], ""
    for l in lines:
        if len(l) < 2:
            continue
        for s in re.split(r"(?<=。)", l):
            if buf and len(buf) + len(s) > size:
                out.append(buf); buf = ""
            buf = (buf + " " + s).strip()[:size * 2]
    if buf:
        out.append(buf)
    seen, uniq = set(), []
    for c in out:
        if len(c) >= 30 and c not in seen:
            seen.add(c); uniq.append(c)
    return uniq[:limit]

# ---- 新着のお知らせ
FEEDS = [("厚生労働省", "https://www.mhlw.go.jp/stf/news.rdf"),
         ("文部科学省", "https://www.mext.go.jp/b_menu/news/index.rdf"),
         ("デジタル庁", "https://www.digital.go.jp/rss/news.xml")]
WANT = re.compile(r"給付|手当|支援金|助成|補助金|減免|免除|無償|貸付|奨学|被災者支援")
SKIP = re.compile(r"会議|検討会|審議会|分科会|部会|委員会|研究会|入札|統計|調査結果|採用|募集要項|議事|調達|研修|意見募集|事業者の公募|処分|逮捕|不正受給")

def parse_date(s):
    s = (s or "").strip()
    try:
        return email.utils.parsedate_to_datetime(s).astimezone(JST).date().isoformat()
    except Exception:
        m = re.match(r"\d{4}-\d\d-\d\d", s)
        return m.group(0) if m else ""

def feed_items(raw, org):
    from defusedxml import ElementTree as ET
    tag = lambda e: e.tag.rsplit("}", 1)[-1]
    out = []
    for it in ET.fromstring(raw).iter():
        if tag(it) not in ("item", "entry"):
            continue
        f = {}
        for c in it:
            f.setdefault(tag(c), (c.text or c.get("href") or "").strip())
        title, url = f.get("title", ""), f.get("link", "")
        host = urllib.parse.urlparse(url).hostname or ""
        if title and url.startswith("https://") and host.endswith(".go.jp") and WANT.search(title) and not SKIP.search(title):
            out.append(dict(title=title[:200], url=url, org=org,
                            date=parse_date(f.get("date") or f.get("pubDate") or f.get("updated") or f.get("published"))))
    return out

def merge_news(old, new, today):
    by = {n["url"]: n for n in old}
    for n in new:
        n["date"] = n["date"] or by.get(n["url"], {}).get("date") or today.isoformat()
        by[n["url"]] = n
    limit = (today - dt.timedelta(days=120)).isoformat()
    return sorted((n for n in by.values() if n["date"] >= limit), key=lambda n: n["date"], reverse=True)[:80]

# ---- 事業者向け補助金（デジタル庁 Jグランツ公開API）
def compact_grants(rows, now):
    out = {}
    for g in rows:
        end = g.get("acceptance_end_datetime") or ""
        if not g.get("id") or not g.get("title") or end[:10] < now.date().isoformat():
            continue
        end_jst = dt.datetime.fromisoformat(end.replace("Z", "+00:00")).astimezone(JST).date().isoformat()
        out[g["id"]] = dict(id=g["id"], t=g["title"][:160], a=(g.get("target_area_search") or "")[:200],
                            m=g.get("subsidy_max_limit") or 0, e=end_jst, n=(g.get("target_number_of_employees") or "")[:40])
    return sorted(out.values(), key=lambda g: g["e"])[:1500]

def fetch_grants(now):
    rows = []
    for kw in ("補助金", "助成", "支援"):
        q = urllib.parse.urlencode(dict(keyword=kw, sort="acceptance_end_datetime", order="ASC", acceptance=1))
        st, raw, _ = get("https://api.jgrants-portal.go.jp/exp/v1/public/subsidies?" + q)
        if st == "ok":
            rows += json.loads(raw).get("result") or []
        time.sleep(2)
    return compact_grants(rows, now)

def load(name, default):
    try:
        return json.loads((DATA / name).read_text("utf-8"))
    except (OSError, ValueError):
        return default

def save(name, obj):
    (DATA / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", "utf-8")

def main():
    now = dt.datetime.now(JST); today = now.date().isoformat()
    programs = load("programs.json", [])
    status = load("status.json", {"programs": {}, "feeds": {}})
    old_corpus = load("corpus.json", [])
    if not programs:
        sys.exit("programs.json が読めません")
    pages, corpus, report = {}, [], []
    for p in programs:
        u = p["url"]
        if u not in pages:
            st, raw, ct = get(u)
            text = ""
            if st == "ok":
                try:
                    text = to_text(raw, ct)
                except Exception as e:
                    print("  解析失敗", u, e); st = "unreachable"
            pages[u] = (st, text)
            if any(q["cite"] for q in programs if q["url"] == u):
                ids = [q["id"] for q in programs if q["url"] == u]
                corpus += [dict(p=ids, u=u, t=c) for c in chunks(text)] if text else [c for c in old_corpus if c["u"] == u]
            time.sleep(2)
        st, text = pages[u]
        prev = status["programs"].get(p["id"], {})
        cur = dict(prev, checked=today)
        if st == "ok":
            st, cur["vals"], cur["why"] = judge(p, text, prev)
        else:
            cur["why"] = ""
        if st == "ok":
            cur["confirmed"] = today
        # 読めなかっただけなら、前回の判定（changed/gone を含む）を保つ
        cur["state"] = prev.get("state", "unreachable") if st == "unreachable" else st
        cur["reach"] = st != "unreachable"
        status["programs"][p["id"]] = cur
        report.append((p["name"], st, cur["why"]))
    ids = {p["id"] for p in programs}
    status["programs"] = {k: v for k, v in status["programs"].items() if k in ids}

    new = []
    for org, url in FEEDS:
        st, raw, _ = get(url)
        try:
            items = feed_items(raw, org) if st == "ok" else []
        except Exception as e:
            print("  フィード解析失敗", url, e); st, items = "unreachable", []
        new += items
        status.setdefault("feeds", {})[org] = dict(state=st, checked=today)
        report.append((f"新着: {org}", st, f"{len(items)}件"))
    save("news.json", merge_news(load("news.json", []), new, now.date()))
    try:
        grants = fetch_grants(now)
    except Exception as e:
        print("  Jグランツ失敗", e); grants = []
    if grants:
        save("grants.json", dict(updated=today, items=grants))
    status["feeds"]["Jグランツ"] = dict(state="ok" if grants else "unreachable", checked=today)
    report.append(("Jグランツ", "ok" if grants else "unreachable", f"{len(grants)}件"))
    status.pop("initial", None)
    status["generated"] = now.isoformat(timespec="minutes")
    save("corpus.json", corpus); save("status.json", status)

    md = "| 対象 | 結果 | 詳細 |\n|---|---|---|\n" + "\n".join(f"| {a} | {b} | {c} |" for a, b, c in report)
    print(md)
    import os
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8").write("## 公式ページの確認結果\n\n" + md + "\n")

if __name__ == "__main__":
    main()
