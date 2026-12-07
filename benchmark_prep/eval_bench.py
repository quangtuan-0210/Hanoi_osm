"""Chấm điểm benchmark Hà Nội: Execution Accuracy (EX) có sai số, chấm riêng câu tìm đường.

Dùng: python eval_bench.py "<dsn>" output/preds_<model>.jsonl [--out output/eval_<model>]
Quy tắc:
- Chạy SQL chuẩn và SQL dự đoán (chỉ đọc, giới hạn 30 s), so KẾT QUẢ, không so chữ.
- Không quan tâm thứ tự dòng, tên cột; được phép thừa cột (ví dụ in thêm khoảng cách),
  miễn là các cột của SQL chuẩn khớp với một nhóm cột của SQL dự đoán.
- Số thực so với sai số tương đối: mặc định 1e-4; câu đo đạc theo `tolerance.rel` (1%).
- route_length: độ dài lệch không quá 10%.
- route_roads: danh sách đường có tên trùng >= 80% (theo tỷ lệ phủ hai chiều).
- Câu có `answer_columns` (hỏi "nơi nào"): nếu không khớp đủ cột thì chỉ cần khớp cột tên.
"""
import argparse, itertools, json, math, os, sys
from collections import Counter, defaultdict
from decimal import Decimal
import psycopg2


def norm(v):
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return float(v)
    if isinstance(v, str):
        return v.strip()
    return v


def close(a, b, rel):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) or math.isnan(b):
            return False
        return abs(a - b) <= max(rel * max(abs(a), abs(b)), 1e-9)
    return a == b


def key(v, rel):
    """Khoá gần đúng để sắp xếp dòng (số làm tròn theo sai số)."""
    if isinstance(v, float):
        return (0, round(v, 2) if rel >= 0.01 else round(v, 4))
    return (1, str(v))


def rows_match(gold, pred, rel):
    """gold, pred: list các tuple đã chuẩn hoá. Cho phép pred thừa cột."""
    if len(gold) != len(pred):
        return False
    if not gold:
        return True
    ng, npc = len(gold[0]), len(pred[0])
    if npc < ng:
        return False
    # ứng viên cho từng cột gold: cột pred có cùng tập giá trị (không kể thứ tự)
    cand = []
    for i in range(ng):
        gi = sorted((r[i] for r in gold), key=lambda v: key(v, rel))
        cs = []
        for j in range(npc):
            pj = sorted((r[j] for r in pred), key=lambda v: key(v, rel))
            if all(close(x, y, rel) for x, y in zip(gi, pj)):
                cs.append(j)
        if not cs:
            return False
        cand.append(cs)
    for combo in itertools.product(*cand):
        if len(set(combo)) < ng:
            continue
        g = sorted(gold, key=lambda r: [key(v, rel) for v in r])
        p = sorted((tuple(r[j] for j in combo) for r in pred), key=lambda r: [key(v, rel) for v in r])
        if all(all(close(x, y, rel) for x, y in zip(a, b)) for a, b in zip(g, p)):
            return True
        if len(cand) > 1 and sum(len(c) for c in cand) > 12:
            break
    return False


def run(cur, sql):
    try:
        cur.execute("SAVEPOINT s")
        cur.execute(sql)
        rows = cur.fetchall()
        cur.execute("RELEASE SAVEPOINT s")
        return [tuple(norm(v) for v in r) for r in rows], None
    except Exception as e:
        cur.execute("ROLLBACK TO SAVEPOINT s")
        return None, str(e).splitlines()[0][:200]


def judge(item, gold, pred):
    intent = item["intent"]
    tol = item.get("tolerance", {})
    if intent == "route_length":
        try:
            g, p = float(gold[0][0]), float(pred[0][0])
            return abs(g - p) <= tol.get("rel", 0.10) * g
        except Exception:
            return False
    if intent == "route_roads":
        gs = {r[0] for r in gold}
        ps = {r[0] for r in pred if r and isinstance(r[0], str)}
        if not gs or not ps:
            return False
        inter = len(gs & ps)
        return min(inter / len(gs), inter / len(ps)) >= tol.get("edge_overlap", 0.80)
    if rows_match(gold, pred, tol.get("rel", 1e-4)):
        return True
    ac = item.get("answer_columns")
    if ac and gold:
        # câu hỏi "nơi nào": chỉ bắt buộc đúng cột tên (cột khoảng cách / số lượng là phụ)
        return rows_match([tuple(r[i] for i in ac) for r in gold], pred, tol.get("rel", 1e-4))
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dsn")
    ap.add_argument("preds")
    ap.add_argument("--bench", default="output/bench_v01.jsonl")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    bench = {json.loads(l)["id"]: json.loads(l) for l in open(a.bench, encoding="utf-8") if l.strip()}
    preds = {}
    for l in open(a.preds, encoding="utf-8"):
        if l.strip():
            r = json.loads(l); preds[r["id"]] = r
    con = psycopg2.connect(a.dsn); con.set_client_encoding("UTF8")
    con.set_session(readonly=True)
    cur = con.cursor()
    cur.execute("SET statement_timeout = '30s'")
    res = []
    for i, (qid, it) in enumerate(bench.items()):
        p = preds.get(qid)
        gold, gerr = run(cur, it["gold_sql"])
        if p is None or p.get("error") or not p.get("pred_sql"):
            ok, perr = False, (p or {}).get("error") or "không có SQL"
        else:
            pred, perr = run(cur, p["pred_sql"])
            ok = pred is not None and gold is not None and judge(it, gold, pred)
        res.append({"id": qid, "level": it["level"], "group": it["group"], "intent": it["intent"], "correct": bool(ok),
                    "exec_error": perr, "gold_error": gerr,
                    "latency_s": (p or {}).get("latency_s"), "tokens": ((p or {}).get("usage") or {}).get("total_tokens")})
        if (i + 1) % 50 == 0:
            print(f"  {i + 1}/{len(bench)}", flush=True)
    con.close()
    out = a.out or os.path.splitext(a.preds)[0].replace("preds_", "eval_")
    with open(out + ".jsonl", "w", encoding="utf-8") as f:
        for r in res:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    # tổng hợp
    def pct(xs):
        return 100 * sum(x["correct"] for x in xs) / max(1, len(xs))
    lines = [f"# Kết quả: {os.path.basename(a.preds)}", "", f"**EX tổng: {pct(res):.1f}%** ({sum(r['correct'] for r in res)}/{len(res)})", "",
             "| Mức | EX | Lỗi chạy SQL |", "|---|---|---|"]
    by = defaultdict(list)
    for r in res:
        by[r["level"]].append(r)
    for lv in sorted(by):
        xs = by[lv]
        lines.append(f"| L{lv} | {pct(xs):.1f}% | {sum(1 for x in xs if x['exec_error'])} |")
    lines += ["", "| Mức | Nhóm | Số câu | EX |", "|---|---|---|---|"]
    byg = defaultdict(list)
    for r in res:
        byg[(r["level"], r["group"])].append(r)
    for (lv, g), xs in sorted(byg.items()):
        lines.append(f"| L{lv} | {g} | {len(xs)} | {pct(xs):.1f}% |")
    lat = [r["latency_s"] for r in res if r["latency_s"]]
    tok = [r["tokens"] for r in res if r["tokens"]]
    if lat:
        lines += ["", f"Độ trễ trung bình: {sum(lat) / len(lat):.2f} s/câu" + (f"; token trung bình: {sum(tok) / len(tok):.0f}" if tok else "")]
    errs = Counter((r["exec_error"] or "")[:70] for r in res if r["exec_error"])
    if errs:
        lines += ["", "Lỗi chạy SQL thường gặp:", ""] + [f"- {n} × `{e}`" for e, n in errs.most_common(8)]
    open(out + ".md", "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines[:12]))


if __name__ == "__main__":
    main()
