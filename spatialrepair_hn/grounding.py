"""Phương pháp 1, Grounded generation: với mỗi câu hỏi, tra KG để lấy GỢI Ý RIÊNG cho câu đó (không có SQL mẫu).

KG là file duy nhất spatialrepair_hn/kg_hanoi.json, dùng chung với SpatialRepair-HN (xem kg.py).
Ba loại gợi ý (theo đề xuất, mục 6: lexical/entity graph, schema graph, function constraint graph):
  1. Khái niệm  : từ tiếng Việt -> bảng / cột / giá trị       (kg["lexicon"])
  2. Địa danh   : tên trong câu hỏi -> tên đúng + bảng + loại   (kg["entity_index"], kg["entity_aliases"])
  3. Hàm / luật : chỉ những luật mà câu hỏi cần                 (kg["function_hints"])

Dùng:  from spatialrepair_hn.grounding import Grounder; Grounder().hints(question, context)
       python -m spatialrepair_hn.grounding "<câu hỏi>"      # in thử gợi ý
"""
import json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from spatialrepair_hn import kg as K   # noqa: E402


class Grounder:
    def __init__(self, path=K.KG_PATH, kg=None):
        kg = kg or json.load(open(path, encoding="utf-8"))
        self.lexicon = [(c["pattern"], c["hint"], c["ignore_case"]) for c in kg["lexicon"]]
        self.aliases = {a: tuple(v) for a, v in kg["entity_aliases"].items()}
        self.stop = set(kg["entity_stop"])
        self.func = kg["function_hints"]
        ent = kg["entity_index"]
        self.index = {}   # tên viết thường -> list (bảng, tên gốc, loại)
        for tb, rows in ent.items():
            for n, t in rows:
                self.index.setdefault(n.lower(), []).append((tb, n, t))
        # tên phường/xã không tiền tố (khi không trùng)
        short = {}
        for n, t in ent["adm_ward"]:
            short.setdefault(n.split(" ", 1)[1].lower(), []).append((n, t))
        self.ward_short = {k: v[0] for k, v in short.items() if len(v) == 1}
        self.by_len = sorted(self.index, key=len, reverse=True)

    def _entities(self, text):
        low = text.lower()
        found, taken = [], [False] * len(low)

        def claim(s, e):
            if any(taken[s:e]):
                return False
            for i in range(s, e):
                taken[i] = True
            return True

        def bounded(s, e):
            return (s == 0 or not low[s - 1].isalnum()) and (e == len(low) or not low[e].isalnum())

        for a, (tb, name, *opt) in self.aliases.items():
            alone = bool(opt and opt[0])
            for m in re.finditer(re.escape(a), low):
                nxt = re.match(r"\s+(\w)", text[m.end():])
                if alone and nxt and nxt.group(1).isupper():   # "bờ hồ Tây": tên riêng đi sau -> không phải bí danh
                    continue
                if bounded(m.start(), m.end()) and claim(m.start(), m.end()):
                    found.append((text[m.start():m.end()], [(tb, name, None)]))
        for m in re.finditer(r"\bga ([^\s,?.;]+(?: [^\s,?.;]+){0,2})", low):   # ga X -> poi station X
            for k in range(3, 0, -1):
                cand = " ".join(m.group(1).split()[:k])
                hits = [h for h in self.index.get(cand, []) if h[2] == "station"]
                if hits and claim(m.start(), m.start() + 3 + len(cand)):
                    found.append((text[m.start():m.start() + 3 + len(cand)], hits)); break
        for nm in self.by_len:
            if len(nm) < 5 or nm in self.stop or any(re.fullmatch(pat, nm, flags=re.I) for pat, _, _ in self.lexicon):
                continue   # tên trùng với từ chỉ khái niệm ("nhà hàng") không phải địa danh
            start = 0
            while True:
                i = low.find(nm, start)
                if i < 0:
                    break
                e = i + len(nm)
                if bounded(i, e) and claim(i, e):
                    found.append((text[i:e], self.index[nm]))
                start = e
        for short, (full, t) in self.ward_short.items():   # "Hoàn Kiếm là phường hay xã?"
            for m in re.finditer(re.escape(short), low):
                if len(short) >= 4 and bounded(m.start(), m.end()) and claim(m.start(), m.end()):
                    found.append((text[m.start():m.end()], [("adm_ward", full, t)]))
        return found

    def hints(self, question, context=None):
        text = " ".join([c["question_vi"] for c in (context or [])] + [question])
        H = []
        # 1. khái niệm
        for pat, hint, ic in self.lexicon:
            if re.search(pat, text, flags=re.I if ic else 0):
                if hint not in H:
                    H.append(hint)
        # 2. địa danh
        for said, hits in self._entities(re.sub(r"\bBV\b", "Bệnh viện", text)):   # viết tắt thường gặp
            hits = sorted(set(hits), key=lambda h: (h[0] != "poi", h[0], h[1], h[2] or ""))[:4]   # thứ tự cố định (trước đây phụ thuộc hash của set)
            desc = "; ".join(f"{tb}.name = '{n}'" + (f" (type '{t}')" if t else "") for tb, n, t in hits)
            H.append(f"\"{said}\" -> {desc}")
        # 3. hàm / luật
        for f in self.func:   # không phân biệt hoa/thường: câu thường bắt đầu bằng chữ hoa ("Những … nào", "Trong phường …", "Đi từ …")
            if all(re.search(p, text, re.I) for p in f["all"]) and not any(re.search(p, text, re.I) for p in f.get("none") or []):
                H.append(f["hint"])
        return H


if __name__ == "__main__":
    for line in Grounder().hints(" ".join(sys.argv[1:])):
        print("-", line)
