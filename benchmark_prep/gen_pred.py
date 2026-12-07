"""Cho LLM sinh SQL cho bộ benchmark Hà Nội (mặc định v0.1) (chạy trên máy có mạng tới máy chủ LLM).

Dùng: python gen_pred.py <model> [--env ../../SpatialRepair/.env] [--workers 4]
     ví dụ máy chủ khác: python gen_pred.py sgl/qwen38-flash-next --env .env.ncpt
     kèm gợi ý từ KG (Grounded generation): thêm --grounded (kết quả: preds_<model>..._kg.jsonl)
Kết quả: output/preds_<model>.jsonl (chạy lại sẽ bỏ qua câu đã có).
"""
import argparse, json, os, re, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))

SCHEMA = """PostgreSQL 18 + PostGIS 3 + pgRouting database `hanoi_osm` (OpenStreetMap data of Hà Nội, Việt Nam).
All geometries are SRID 4326 (lon/lat degrees). Use ONLY these 7 tables:

1. adm_tinh(id, name, code, ma_dinh_danh, geom MultiPolygon) - the city boundary (1 row, Hà Nội).
2. adm_ward(id, name, type, tinh_id -> adm_tinh.id, geom MultiPolygon) - 121 wards/communes.
   type IN ('Phường','Xã'); name includes the prefix, e.g. 'Phường Bạch Mai', 'Xã Phú Nghĩa'. There are no districts (quận/huyện).
3. poi(id, osm_id, name, type, geom Point) - points of interest.
   type IN ('bus_stop','restaurant','school','atm','hospital','hotel','bank','marketplace','station','bus_station').
4. building(id, osm_id, name, type, amenity, addr_housenumber, geom MultiPolygon) - building footprints.
   type examples: yes, house, apartments, school, terrace, hospital, university, industrial, temple, residential, kindergarten,
   office, warehouse, dormitory, college, commercial, detached, government, hotel.
   amenity examples: place_of_worship, community_centre, police, townhall, fuel, bank, cafe, clinic, post_office, library,
   marketplace, courthouse, pharmacy, kindergarten.
5. traffic(id, osm_id, name, type, subtype, width, surface, oneway bool, is_bridge bool, is_tunnel bool, geom LineString,
   source, target, cost, reverse_cost) - road and rail network, already split at intersections (one named road = many rows).
   type IN ('highway','railway'). subtype examples: motorway, motorway_link, trunk, primary, secondary, tertiary, residential,
   service, footway, path, steps, track, unclassified, living_street, rail.
   cost = segment length in metres; reverse_cost = -1 for one-way segments. pgRouting vertices: traffic_vertices_pgr(id, the_geom).
6. water_body(id, osm_id, name, type, area_m2, perimeter_m, length_m, centroid_geom, ward_id, geom) - lakes, ponds, rivers.
   type examples: water, pond, canal, lake, ditch, stream, river, drain, reservoir. Rivers are mostly LineStrings.
7. landuse_area(id, osm_id, name, type, geom MultiPolygon) - land use.
   type IN ('allotments','cemetery','commercial','farmland','forest','industrial','meadow','park','residential').

Answer with ONE PostgreSQL query only, inside a ```sql code block, no explanation."""


def load_env(path):
    env = {}
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"')
    return env


def extract_sql(text):
    m = re.findall(r"```(?:sql)?\s*(.*?)```", text or "", re.S | re.I)
    sql = (m[-1] if m else (text or "")).strip()
    return sql.rstrip(";").strip()


def call(env, model, messages, extra):
    body = {"model": model, "messages": messages, "temperature": 0, "max_tokens": 4096, **extra}
    req = urllib.request.Request(env["LLM_BASE_URL"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + env["LLM_API_KEY"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.load(r)
    return d["choices"][0]["message"].get("content") or "", d.get("usage", {})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--env", default=os.path.join(HERE, "..", "..", "SpatialRepair", ".env"))
    ap.add_argument("--bench", default=os.path.join(HERE, "output", "bench_v01.jsonl"))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--tag", default="", help="hậu tố tên file kết quả, ví dụ _v01 khi chạy bộ câu khác")
    ap.add_argument("--grounded", action="store_true", help="kèm gợi ý tra từ KG cho từng câu (Grounded generation)")
    a = ap.parse_args()
    env = load_env(a.env)
    extra = {"reasoning_effort": "low"} if "gpt-oss" in a.model else \
            {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}} if "Qwen3.5" in a.model else {}
    suffix = a.tag + ("_kg" if a.grounded else "")
    grounder = None
    if a.grounded:
        sys.path.insert(0, os.path.dirname(HERE))
        from spatialrepair_hn.grounding import Grounder
        grounder = Grounder()
    system = SCHEMA
    out = os.path.join(HERE, "output", f"preds_{a.model.replace('/', '_')}{suffix}.jsonl")
    done = set()
    if os.path.exists(out):
        recs = [json.loads(l) for l in open(out, encoding="utf-8") if l.strip()]
        ok = {r["id"]: r for r in recs if not r.get("error")}   # câu lỗi mạng sẽ được hỏi lại
        with open(out, "w", encoding="utf-8") as f:
            for r in ok.values():
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        done = set(ok)
    items = [json.loads(l) for l in open(a.bench, encoding="utf-8") if l.strip()]
    todo = [it for it in items if it["id"] not in done]
    print(f"{a.model}: {len(done)} đã có, còn {len(todo)}", flush=True)
    lock = threading.Lock()

    def work(it):
        msgs = [{"role": "system", "content": system}]
        for c in it.get("context", []):
            msgs += [{"role": "user", "content": c["question_vi"]},
                     {"role": "assistant", "content": "```sql\n" + c["gold_sql"] + "\n```"}]
        q = it["question_vi"]
        if grounder:
            h = grounder.hints(q, it.get("context"))
            if h:
                q += "\n\nGợi ý từ đồ thị tri thức (KG):\n" + "\n".join("- " + x for x in h)
        msgs.append({"role": "user", "content": q})
        t0 = time.time(); err = None; text = ""; usage = {}
        for attempt in range(3):
            try:
                text, usage = call(env, a.model, msgs, extra); err = None; break
            except Exception as e:
                err = f"{type(e).__name__}: {e}"[:200]; time.sleep(3 * (attempt + 1))
        rec = {"id": it["id"], "model": a.model, "pred_sql": extract_sql(text), "raw": text[:4000],
               "latency_s": round(time.time() - t0, 2), "usage": usage, "error": err}
        with lock:
            with open(out, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return it["id"]

    n = 0
    with ThreadPoolExecutor(a.workers) as ex:
        for _ in ex.map(work, todo):
            n += 1
            if n % 25 == 0:
                print(f"  {n}/{len(todo)}", flush=True)
    print("xong", flush=True)


if __name__ == "__main__":
    main()
