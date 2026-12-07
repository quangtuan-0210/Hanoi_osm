"""Thực nghiệm SpatialRepair-HN trên benchmark Hà Nội.

python -m spatialrepair_hn.experiments kg       "<dsn>"     # dựng KG -> spatialrepair_hn/kg_hanoi.json
python -m spatialrepair_hn.experiments mutants  "<dsn>"     # sinh kho SQL lỗi -> benchmark_prep/output/mutants_v01.jsonl
python -m spatialrepair_hn.experiments run      "<dsn>" [preds.jsonl]
    không có preds: chạy trên kho SQL lỗi + 400 SQL chuẩn  -> benchmark_prep/output/repair_mut_v01.md
    có preds      : sửa SQL do LLM sinh rồi chấm lại EX     -> benchmark_prep/output/repair_<model>.md
"""
import json, os, sys, time
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BP = os.path.join(ROOT, "benchmark_prep")
sys.path.insert(0, BP)
sys.path.insert(0, ROOT)
from spatialrepair_hn import kg as K                                  # noqa: E402
from spatialrepair_hn.rules import detect, parse, render, DESCRIPTIONS, CODES, check_runtime  # noqa: E402
from spatialrepair_hn.mutate import GENERATORS, MUT_CODES              # noqa: E402
from spatialrepair_hn.engine import repair, PgExecutor                 # noqa: E402
import eval_bench as EV                                                   # noqa: E402

KG_PATH = os.path.join(HERE, "kg_hanoi.json")
BENCH = os.environ.get("HN_BENCH", os.path.join(BP, "output", "bench_v01.jsonl"))   # đổi bộ câu: đặt biến HN_BENCH
MUT = os.path.join(BP, "output", "mutants_v01.jsonl")


def bench():
    return [json.loads(l) for l in open(BENCH, encoding="utf-8") if l.strip()]


def rows_of(ex, sql):
    r = ex(sql)
    if r["status"] != "ok":
        return None
    return [tuple(EV.norm(v) for v in row) for row in r["rows"]]


def same(item, gold_rows, rows):
    return rows is not None and gold_rows is not None and EV.judge(item, gold_rows, rows)


def cmd_mutants(dsn, cap_per_code=60):
    kg = K.load(KG_PATH); ex = PgExecutor(dsn, 20); B = bench()
    by_code = defaultdict(list)
    for it in B:
        base = render(parse(it["gold_sql"]))
        g = rows_of(ex, it["gold_sql"])
        for code, gen in GENERATORS.items():
            try:
                muts = gen(base, it["question_vi"], kg)
            except Exception:
                muts = []
            for msql, desc in muts:
                if msql == base:
                    continue
                r = rows_of(ex, msql)
                if same(it, g, r):          # đột biến không làm đổi kết quả -> không phải lỗi thật, bỏ
                    continue
                by_code[code].append({"mid": f"{it['id']}#{code}#{len(by_code[code])}", "id": it["id"], "level": it["level"],
                                      "group": it["group"], "intent": it["intent"], "question_vi": it["question_vi"],
                                      "code": code, "mutation": desc, "mutant_sql": msql,
                                      "exec_status": "ok" if r is not None else "error"})
    import random
    rnd = random.Random(7)
    out = []
    for code in sorted(by_code, key=MUT_CODES.index):
        xs = by_code[code]
        rnd.shuffle(xs)
        out += sorted(xs[:cap_per_code], key=lambda m: m["id"])
    with open(MUT, "w", encoding="utf-8") as f:
        for m in out:
            f.write(json.dumps(m, ensure_ascii=False) + "\n")
    print("kho SQL lỗi:", len(out), dict(Counter(m["code"] for m in out)))


def cmd_run_mut(dsn):
    kg = K.load(KG_PATH); ex = PgExecutor(dsn, 20); B = {b["id"]: b for b in bench()}
    M = [json.loads(l) for l in open(MUT, encoding="utf-8") if l.strip()]
    res = []
    t0 = time.time()
    for m in M:
        it = B[m["id"]]
        g = rows_of(ex, it["gold_sql"])
        t = time.time()
        found = {f.code for f in detect(m["mutant_sql"], m["question_vi"], kg) if f.level == "error"}
        r_m = ex(m["mutant_sql"])
        if r_m.get("status") == "error":            # lỗi chỉ lộ ra khi chạy (T2)
            found |= {f.code for f in check_runtime(r_m.get("error"))}
        rr = repair(m["mutant_sql"], m["question_vi"], kg, ex)
        dt = time.time() - t
        ok = same(it, g, rows_of(ex, rr.sql_out))
        res.append(dict(mid=m["mid"], code=m["code"], level=m["level"], detected=m["code"] in found, any_flag=bool(found),
                        fixed=ok, abstained=rr.abstained, changed=rr.changed, edits=rr.edits, latency=dt))
    # SQL chuẩn: báo oan + làm hỏng
    gold_res = []
    for it in B.values():
        g = rows_of(ex, it["gold_sql"])
        found = [f.code for f in detect(it["gold_sql"], it["question_vi"], kg) if f.level == "error"]
        rr = repair(it["gold_sql"], it["question_vi"], kg, ex)
        broke = rr.changed and not same(it, g, rows_of(ex, rr.sql_out))
        gold_res.append(dict(id=it["id"], flagged=bool(found), codes=found, changed=rr.changed, broke=broke))
    n = len(res); pct = lambda a, b: 100 * a / max(1, b)
    det = sum(r["detected"] for r in res); fix = sum(r["fixed"] for r in res); ab = sum(r["abstained"] for r in res)
    fp = sum(g["flagged"] for g in gold_res); brk = sum(g["broke"] for g in gold_res)
    # độ chính xác phát hiện: dương = SQL lỗi, âm = SQL chuẩn
    tp = sum(r["any_flag"] for r in res); P = pct(tp, tp + fp); R = pct(tp, n); F1 = 2 * P * R / max(1e-9, P + R)
    L = ["# SpatialRepair-HN trên kho SQL lỗi (benchmark Hà Nội v0.1)", "",
         f"Kho: {n} SQL lỗi có nhãn, sinh từ 400 SQL chuẩn; mỗi lỗi đều làm đổi kết quả. Không dùng LLM.", "",
         "| Chỉ số | Giá trị |", "|---|---|",
         f"| EX trước khi sửa (SQL lỗi) | 0.0% |",
         f"| **EX sau khi sửa (= tỷ lệ sửa đúng, RSR)** | **{pct(fix, n):.1f}%** ({fix}/{n}) |",
         f"| Phát hiện đúng mã lỗi | {pct(det, n):.1f}% |",
         f"| Từ chối sửa | {pct(ab, n):.1f}% |",
         f"| Phát hiện lỗi: Precision / Recall / F1 | {P:.1f} / {R:.1f} / {F1:.1f} |",
         f"| Báo oan trên 400 SQL chuẩn | {fp}/400 |",
         f"| Làm hỏng SQL chuẩn (RGR) | {brk}/400 |",
         f"| Thời gian sửa trung bình | {sum(r['latency'] for r in res) / max(1, n):.2f} s/câu |", "",
         "## Theo mã lỗi", "", "| Mã | Loại lỗi | Số câu | Phát hiện | Sửa đúng | Từ chối |", "|---|---|---|---|---|---|"]
    byc = defaultdict(list)
    for r in res:
        byc[r["code"]].append(r)
    for c in sorted(byc, key=MUT_CODES.index):
        xs = byc[c]
        L.append(f"| {c} | {DESCRIPTIONS[c]} | {len(xs)} | {pct(sum(x['detected'] for x in xs), len(xs)):.0f}% | "
                 f"{pct(sum(x['fixed'] for x in xs), len(xs)):.0f}% | {pct(sum(x['abstained'] for x in xs), len(xs)):.0f}% |")
    L += ["", "## Theo mức", "", "| Mức | Số câu | Sửa đúng |", "|---|---|---|"]
    byl = defaultdict(list)
    for r in res:
        byl[r["level"]].append(r)
    for lv in sorted(byl):
        xs = byl[lv]; L.append(f"| L{lv} | {len(xs)} | {pct(sum(x['fixed'] for x in xs), len(xs)):.1f}% |")
    if fp:
        L += ["", "Báo oan trên SQL chuẩn: " + ", ".join(f"{g['id']} ({'/'.join(g['codes'])})" for g in gold_res if g["flagged"])]
    out = os.path.join(BP, "output", "repair_mut_v01")
    open(out + ".md", "w", encoding="utf-8").write("\n".join(L) + "\n")
    with open(out + ".jsonl", "w", encoding="utf-8") as f:
        for r in res + gold_res:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("\n".join(L)); print(f"({time.time() - t0:.0f} s)")


def cmd_run_preds(dsn, preds_path):
    kg = K.load(KG_PATH); ex = PgExecutor(dsn, 30); B = bench()
    P = {json.loads(l)["id"]: json.loads(l) for l in open(preds_path, encoding="utf-8") if l.strip()}
    res = []
    for it in B:
        p = P.get(it["id"]) or {}
        sql = p.get("pred_sql") or ""
        g = rows_of(ex, it["gold_sql"])
        before = bool(sql) and same(it, g, rows_of(ex, sql))
        if sql:
            t = time.time(); rr = repair(sql, it["question_vi"], kg, ex); dt = time.time() - t
            after = same(it, g, rows_of(ex, rr.sql_out)); edits, ab, ch = rr.edits, rr.abstained, rr.changed
        else:
            after, edits, ab, ch, dt = False, [], False, False, 0
        res.append(dict(id=it["id"], level=it["level"], group=it["group"], before=before, after=after, edits=edits,
                        abstained=ab, changed=ch, latency=dt, sql_out=rr.sql_out if sql else ""))
    n = len(res); pct = lambda a, b: 100 * a / max(1, b)
    wrong = [r for r in res if not r["before"]]; right = [r for r in res if r["before"]]
    rsr = sum(r["after"] for r in wrong); rgr = sum(not r["after"] for r in right)
    name = os.path.basename(preds_path).replace("preds_", "").replace(".jsonl", "")
    L = [f"# SpatialRepair-HN sửa SQL của {name}", "",
         f"| | EX |", "|---|---|", f"| Trước khi sửa | {pct(sum(r['before'] for r in res), n):.1f}% |",
         f"| **Sau khi sửa** | **{pct(sum(r['after'] for r in res), n):.1f}%** |", "",
         f"Sửa đúng (RSR): {rsr}/{len(wrong)} = {pct(rsr, len(wrong)):.1f}% · Làm hỏng (RGR): {rgr}/{len(right)} = {pct(rgr, len(right)):.1f}% · "
         f"Từ chối: {pct(sum(r['abstained'] for r in res), n):.1f}% · Thời gian: {sum(r['latency'] for r in res) / n:.2f} s/câu", "",
         "| Mức | Trước | Sau |", "|---|---|---|"]
    byl = defaultdict(list)
    for r in res:
        byl[r["level"]].append(r)
    for lv in sorted(byl):
        xs = byl[lv]
        L.append(f"| L{lv} | {pct(sum(x['before'] for x in xs), len(xs)):.1f}% | {pct(sum(x['after'] for x in xs), len(xs)):.1f}% |")
    codes = Counter(c for r in res if r["after"] and not r["before"] for c in r["edits"])
    L += ["", "Các phép sửa trong những câu được sửa đúng: " + ", ".join(f"{c} ({DESCRIPTIONS.get(c, c)}): {k}" for c, k in codes.most_common())]
    out = os.path.join(BP, "output", f"repair_{name}")
    open(out + ".md", "w", encoding="utf-8").write("\n".join(L) + "\n")
    with open(out + ".jsonl", "w", encoding="utf-8") as f:
        for r in res:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    cmd, dsn = sys.argv[1], sys.argv[2]
    if cmd == "kg":
        json.dump(K.build(dsn), open(KG_PATH, "w", encoding="utf-8"), ensure_ascii=False); print("đã ghi", KG_PATH)
    elif cmd == "mutants":
        cmd_mutants(dsn)
    elif cmd == "run" and len(sys.argv) > 3:
        cmd_run_preds(dsn, sys.argv[3])
    elif cmd == "run":
        cmd_run_mut(dsn)
