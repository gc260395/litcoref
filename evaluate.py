"""Score systems against the gold annotation, slot by slot.

A slot is (predicate, case). Gold slots come from the workbook (via the same
code as sheet2tei.py). Systems:
  * --kwja             KWJA's own predictions, read from the KNP file
  * --pred NAME=FILE   any other system, as a TSV with columns pid, case, entity
                       (llm_predict.py writes this format)
  * --vote NAME=F1,F2  majority vote over several such files

KWJA points to a base phrase, not an entity. Its target is mapped to the gold
mention containing that base phrase; exophora is mapped as follows:
  著者 -> the speaker inside a quotation, else --author (default: narrator)
  読者 -> the addressee inside a quotation, else nothing
  不特定:人 -> unspec_person;  any other target -> "other" (not a character)

Usage:
    uv run python evaluate.py data/sangetsuki/sangetsuki.knp data/sangetsuki/sangetsuki.txt data/sangetsuki/sangetsuki_v02.xlsx --kwja \\
        --pred qwen_a=runs/sangetsuki/sangetsuki_qwen_a_full.tsv --out runs/sangetsuki/sangetsuki_qwen_a_full.eval.tsv
    (for 舞姫, whose narrator is a character:  --author oota-toyotarou)
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict

from openpyxl import load_workbook

from litcoref_common import build_corpus
from sheet2tei import (Problems, apply_quote_column, categorize, read_entities, read_mentions,
                       read_quotes, read_slots)

KWJA_CASES = {"ガ": "ga", "ヲ": "wo", "ニ": "ni", "ガ２": "ga2", "ガ2": "ga2"}
EVAL_CASES = ["ga", "wo", "ni", "ga2"]
NONE = "none"
OTHER = "other"


# ------------------------------------------------------------------ gold

def load_gold(knp, text, sheet):
    corpus = build_corpus(knp, text)
    P = Problems()
    wb = load_workbook(sheet, data_only=True)
    ents = read_entities(wb, P)
    apply_quote_column(wb, corpus, P)
    quotes = read_quotes(wb, corpus, ents, P)
    mentions, bridging = read_mentions(wb, corpus, ents, P)
    slots = [s for s in read_slots(wb, corpus, ents, bridging, P) if s.case in EVAL_CASES]
    categorize(corpus, slots, mentions, ents)
    if P.errors:
        raise SystemExit("The workbook has errors; run sheet2tei.py first and fix them.\n" + "\n".join(P.errors))
    return corpus, ents, quotes, mentions, slots


# ------------------------------------------------------------------ KWJA

def kwja_predictions(corpus, mentions, quotes, author: str) -> dict[tuple[str, str], set[str]]:
    ent_of_token = {t.gidx: m.entity for m in mentions for t in m.tokens}
    pid_of = {(p.sidx, p.bp): p.pid for p in corpus.preds}
    out: dict[tuple[str, str], set[str]] = defaultdict(set)
    for s in corpus.sents:
        for bp in s.knp.base_phrases:
            pid = pid_of.get((s.idx, bp.index))
            if pid is None:
                continue
            head = corpus.bp_head_token(s.idx, bp.index)
            q = quotes.get(head.quote, {}) if head.quote else {}
            for r in bp.rel_tags:
                case = KWJA_CASES.get(r.type)
                if case is None:
                    continue
                if r.sid and r.base_phrase_index is not None and r.sid in corpus.sent_by_kwja_sid:
                    ts = corpus.sent_by_kwja_sid[r.sid]
                    toks = corpus.bp_tokens(ts.idx, r.base_phrase_index)
                    found = [ent_of_token[t.gidx] for t in toks if t.gidx in ent_of_token]
                    ent = found[-1] if found else OTHER
                elif r.target == "著者":
                    ent = q.get("who") or author
                elif r.target == "読者":
                    ent = q.get("toWhom") or OTHER
                elif r.target == "不特定:人":
                    ent = "unspec_person"
                else:
                    ent = OTHER
                out[(pid, case)].add(ent)
    return out


def vote_predictions(paths: list[str]) -> dict[tuple[str, str], set[str]]:
    """Majority vote over several prediction files: an entity wins a slot if more than half chose it."""
    votes: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for path in paths:
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                votes[(row["pid"], row["case"])][(row.get("entity") or NONE).strip()] += 1
    out: dict[tuple[str, str], set[str]] = defaultdict(set)
    for key, c in votes.items():
        ent, n = c.most_common(1)[0]
        if n > len(paths) / 2 and ent != NONE:
            out[key].add(ent)
    return out


def file_predictions(path) -> dict[tuple[str, str], set[str]]:
    out: dict[tuple[str, str], set[str]] = defaultdict(set)
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            ent = (row.get("entity") or "").strip()
            if ent and ent != NONE:
                out[(row["pid"], row["case"])].add(ent)
    return out


# ------------------------------------------------------------------ scoring

def judge(gold: str, pred: set[str], ents) -> tuple[bool, bool]:
    """(strict, lenient). Strict: exactly the gold entity, or exactly its members.
    Lenient: the gold entity, one of its members, or a group containing it."""
    chars = {e for e in pred if e != OTHER}
    members = set(ents[gold].members) if gold in ents else set()
    strict = chars == {gold} or (bool(members) and chars == members)
    lenient = gold in chars or bool(chars & members) or any(gold in ents[e].members for e in chars if e in ents)
    return strict, lenient


def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return p, r, f


def write_wide(path, corpus, ents, gold, all_preds, extra_fp, pred_by_pid) -> None:
    """Slots × systems, most-missed first: where many systems disagree with the gold,
    either the slot is hard or the gold annotation may need a second look."""
    names = [n for n in all_preds if not n.startswith("baseline(")]
    keys = set(gold) | {key for name, key, _ in extra_fp if name in names}
    case_order = {c: i for i, c in enumerate(EVAL_CASES)}
    rows = []
    for key in keys:
        pid, case = key
        s = gold.get(key)
        shown, wrong_by, wrong_answers = [], [], Counter()
        for n in names:
            pr = all_preds[n].get(key, set())
            chars = {e for e in pr if e != OTHER}
            ok = judge(s.entity, pr, ents)[0] if s else not chars
            text = " ".join(sorted(pr)) or "none"
            shown.append(text)
            if not ok:
                wrong_by.append(n)
                wrong_answers[text] += 1
        if not wrong_by and s is None:
            continue
        top = wrong_answers.most_common(1)
        pp = pred_by_pid[pid]
        head = corpus.tok_by_id[pp.head_tid]
        rows.append((-len(wrong_by), int(pid[1:]) if pid[1:].isdigit() else 0, case_order.get(case, 9), [
            f"{pid}-{case}", corpus.sents[pp.sidx].sid, case, pp.surface,
            s.entity if s else "", len(wrong_by), f"{top[0][0]}×{top[0][1]}" if top else "",
            s.category if s else "empty_in_gold", "" if (s is None or s.dist is None) else s.dist,
            "会話文" if head.quote else "地の文", *shown, " ".join(wrong_by),
            corpus.marked_sentence(pp.sidx, pp.bp)]))
    rows.sort(key=lambda r: r[:3])
    with open(path, "w", encoding="utf-8-sig", newline="") as f:      # BOM: Excel opens it as UTF-8
        w = csv.writer(f, delimiter="\t")
        w.writerow(["key", "sid", "case", "predicate", "gold", "n_wrong", "top_wrong", "category", "dist_sent",
                    "text", *names, "wrong_by", "sentence"])
        for *_, r in rows:
            w.writerow(r)
    print(f"Wrote {path}: {len(rows)} slots, {len(names)} systems")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("knp"); ap.add_argument("text"); ap.add_argument("sheet")
    ap.add_argument("--kwja", action="store_true", help="score KWJA's predictions from the KNP file")
    ap.add_argument("--pred", action="append", default=[], metavar="NAME=FILE")
    ap.add_argument("--vote", action="append", default=[], metavar="NAME=FILE1,FILE2,...",
                    help="majority vote over several runs (e.g. prompt variants)")
    ap.add_argument("--author", default="narrator", help="entity for KWJA's 著者 outside quotations")
    ap.add_argument("--merge-ni-ga2", action="store_true",
                    help="treat ニ and ガ２ as one experiencer slot (they differ only by annotation convention)")
    ap.add_argument("--out", help="per-slot TSV for error analysis (gold slots, plus answers on slots "
                                  "empty in gold, category empty_in_gold)")
    ap.add_argument("--cases", default="ga,wo,ni,ga2",
                    help="cases to score for every system (e.g. ga,wo,ni to leave ガ２ out)")
    ap.add_argument("--only-predicted", action="store_true",
                    help="score only predicates present in every --pred/--vote file (for partial runs)")
    ap.add_argument("--wide", metavar="FILE",
                    help="one row per slot, one column per system, sorted by how many systems got it wrong "
                         "(gold slots and slots empty in gold that some system filled; baseline left out)")
    ap.add_argument("--baseline", action="store_true",
                    help="add a baseline that answers the most frequent gold character for every ガ slot")
    args = ap.parse_args()

    corpus, ents, quotes, mentions, slots = load_gold(args.knp, args.text, args.sheet)
    kwja_pids = {p.pid for p in corpus.preds}
    keep_cases = {c.strip() for c in args.cases.split(",")}
    slots = [s for s in slots if s.case in keep_cases]
    added = [s for s in slots if s.pid not in kwja_pids]
    slots = [s for s in slots if s.pid in kwja_pids]
    norm = (lambda c: "ni" if c == "ga2" else c) if args.merge_ni_ga2 else (lambda c: c)

    systems: dict[str, dict] = {}
    if args.kwja:
        systems["kwja"] = kwja_predictions(corpus, mentions, quotes, args.author)
    for spec in args.pred:
        name, _, path = spec.partition("=")
        systems[name] = file_predictions(path)
    for spec in args.vote:
        name, _, paths = spec.partition("=")
        systems[name] = vote_predictions(paths.split(","))
    if args.baseline:
        top = Counter(s.entity for s in slots if s.case == "ga").most_common(1)[0][0]
        systems[f"baseline({top})"] = {(p.pid, "ga"): {top} for p in corpus.preds}
    if args.only_predicted:
        files = [spec.partition("=")[2] for spec in args.pred]
        files += [f for spec in args.vote for f in spec.partition("=")[2].split(",")]
        covered = None
        for path in files:
            with open(path, encoding="utf-8") as f:
                pids = {row["pid"] for row in csv.DictReader(f, delimiter="\t")}
            covered = pids if covered is None else covered & pids
        if covered is not None:
            slots = [s for s in slots if s.pid in covered]
            kwja_pids = kwja_pids & covered
            for name in systems:
                systems[name] = {k: v for k, v in systems[name].items() if k[0] in covered}
            print(f"Scoring only the {len(covered)} predicates covered by the prediction files")
    systems = {n: {k: v for k, v in pr.items() if k[1] in keep_cases} for n, pr in systems.items()}
    if not systems:
        raise SystemExit("Nothing to score: give --kwja, --pred NAME=FILE or --vote NAME=FILES.")

    def merged(pred):
        out = defaultdict(set)
        for (pid, case), v in pred.items():
            out[(pid, norm(case))] |= v
        return out

    gold = {(s.pid, norm(s.case)): s for s in slots}
    mention_type = {}
    for s in slots:
        mention_type[s.key] = s.mention.type if (s.category == "dep" and s.mention) else ""

    print(f"Gold: {len(slots)} slots on KWJA-detected predicates"
          + (f"; {len(added)} more on predicates KWJA missed (not scored below)" if added else ""))
    rows_out, extra_fp = [], []
    all_preds: dict[str, dict] = {}
    pred_by_pid = {p.pid: p for p in corpus.preds}
    for name, raw in systems.items():
        pred = merged(raw)
        all_preds[name] = pred
        tp = tp_l = fp = wrong = 0
        by = defaultdict(Counter)
        case_fp = Counter()
        for key, s in gold.items():
            ok, ok_l = judge(s.entity, pred.get(key, set()), ents)
            tp += ok; tp_l += ok_l
            if not ok and {e for e in pred.get(key, set()) if e != OTHER}:
                wrong += 1      # a wrong character is a false positive as well as a miss
                case_fp[norm(s.case)] += 1
            head = corpus.tok_by_id[s.head_tid]
            groups = {"case": norm(s.case), "category": s.category,
                      "text": "会話文" if head.quote else "地の文"}
            if mention_type[s.key]:
                groups["dep mention"] = mention_type[s.key]
            for g, v in groups.items():
                by[g][(v, "n")] += 1
                by[g][(v, "ok")] += ok
        for key, v in pred.items():
            chars = {e for e in v if e != OTHER}
            if key not in gold and chars and key[0] in kwja_pids:
                fp += 1
                case_fp[key[1]] += 1
                extra_fp.append((name, key, sorted(v)))
        fn = len(gold) - tp
        p, r, f = prf(tp, fp + wrong, fn)
        _, r_l, _ = prf(tp_l, fp + wrong, len(gold) - tp_l)
        print(f"\n== {name}\n   P {p:.3f}  R {r:.3f}  F1 {f:.3f}   (lenient recall {r_l:.3f}; false positives: "
              f"{fp} on slots empty in gold, {wrong} wrong character)")
        line = []
        for c in sorted({v for v, _ in by["case"]} | set(case_fp)):
            n, okc = by["case"][(c, "n")], by["case"][(c, "ok")]
            cp, cr, cf = prf(okc, case_fp[c], n - okc)
            line.append(f"{c} P {cp:.2f} R {cr:.2f} F1 {cf:.2f} ({case_fp[c]} fp)")
        print("   by case     " + "   ".join(line))
        for g in ("case", "category", "text", "dep mention"):
            vals = sorted({v for v, _ in by[g]})
            print(f"   {g:<12}" + "  ".join(f"{v} {by[g][(v, 'ok')]}/{by[g][(v, 'n')]}"
                                          f" ({by[g][(v, 'ok')] / by[g][(v, 'n')]:.2f})" for v in vals))
        for key, s in gold.items():
            rows_out.append((name, s, sorted(pred.get(key, set()))))

    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter="\t")
            w.writerow(["system", "key", "sid", "predicate", "case", "gold", "pred", "strict", "lenient",
                        "category", "dist_sent", "text", "sentence"])
            for name, s, pr in rows_out:
                ok, ok_l = judge(s.entity, set(pr), ents)
                head = corpus.tok_by_id[s.head_tid]
                w.writerow([name, s.key, corpus.sents[s.sidx].sid, s.surface, s.case, s.entity, " ".join(pr),
                            int(ok), int(ok_l), s.category, "" if s.dist is None else s.dist,
                            "会話文" if head.quote else "地の文", corpus.marked_sentence(s.sidx, s.bp)])
            for name, (pid, case), pr in extra_fp:     # answers on slots that are empty in gold
                pp = pred_by_pid[pid]
                head = corpus.tok_by_id[pp.head_tid]
                w.writerow([name, f"{pid}-{case}", corpus.sents[pp.sidx].sid, pp.surface, case, "", " ".join(pr),
                            0, 0, "empty_in_gold", "", "会話文" if head.quote else "地の文",
                            corpus.marked_sentence(pp.sidx, pp.bp)])
        print(f"\nWrote {args.out}")

    if args.wide:
        write_wide(args.wide, corpus, ents, gold, all_preds, extra_fp, pred_by_pid)


if __name__ == "__main__":
    main()
