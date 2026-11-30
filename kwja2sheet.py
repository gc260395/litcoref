"""KWJA output + source text  ->  annotation workbook (.xlsx).

The workbook is blind: it contains KWJA's tokens, base phrases, dependencies
and predicate list, but none of KWJA's argument or coreference predictions.
Those go to a separate file (<out>.kwja.tsv) for evaluation later.

Usage:
    uv run python kwja2sheet.py runs/sangetsuki/sangetsuki.knp runs/sangetsuki/sangetsuki.txt -o runs/sangetsuki/sangetsuki.xlsx
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from litcoref_common import SCHEMA_VERSION, build_corpus, sha1_of

MAX_ROWS = 100000
ENT_RANGE = "=entities!$A$2:$A$500"

HEADER_FONT = Font(bold=True)
HEADER_FILL = PatternFill("solid", fgColor="DDDDDD")
BAND_FILL = PatternFill("solid", fgColor="F3F6FA")
INPUT_FILL = PatternFill("solid", fgColor="FFF8E1")

README = [
    "Literary coreference annotation workbook (schema v" + SCHEMA_VERSION + ")",
    "",
    "Columns with a yellow header are for you to fill in. Do not edit tid, sid, pid or token text.",
    "Sorting and filtering are fine: rows are matched back by id.",
    "",
    "entities: one row per character. id = short ASCII name (richo, ensan). kind = character | group | exophora | place.",
    "  narrator and unspec_person (不特定:人) are predefined, for zero slots only. Ids must not look like s1, w1, m1, p1, q1.",
    "  members: for a group made of defined characters (otaro_elise: otaro elise). Leave empty for unnamed groups (供廻り).",
    "",
    "tokens: mark overt mentions of entities.",
    "  BI: B on the first token of a mention, I on the following tokens. A single-token mention can leave BI blank.",
    "  entity / type / subtype / feature go on the B token only.",
    "  type = name | np | pron.  subtype: pron = 1st | 2nd | 3rd | refl | dem;  np = dem (demonstrative + noun) or empty.",
    "  feature = optional free label (e.g. transformed for the tiger).",
    "  no_arg = for a noun whose ノ-argument is a character (李徴の声 -> on 声: richo). Put it on the noun's head token.",
    "",
    "predicates: for each predicate, write the entity filling ガ / ヲ / ニ / ガ２, if a character fills it.",
    "  ガ２ = experiencer or possessor in a double-nominative frame (袁傪は聞き憶えがあった, 己は気が付いた).",
    "  Use the surface cases of the predicate as written (passive, causative, potential included).",
    "  Leave a slot empty if no character fills it. Whether the argument is overt or zero is computed later.",
    "  override: only if the computed category is wrong, e.g.  ガ=inter  or  ガ=dep, ニ=intra",
    "  To add a predicate KWJA missed: new row, pid empty, head_tid = token id of the predicate's head word.",
    "",
    "quotes: who = speaker, toWhom = addressee (optional). One row per quotation. Quotations come from the tokens sheet's quote column, which starts with the 「」 quotations and can be corrected by hand (see README.md).",
]


def style_header(ws, input_cols: set[str]) -> None:
    for cell in ws[1]:
        cell.font = HEADER_FONT
        cell.fill = INPUT_FILL if cell.value in input_cols else HEADER_FILL
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def add_list(ws, formula: str, col_letter: str) -> None:
    dv = DataValidation(type="list", formula1=formula, allow_blank=True, showErrorMessage=True)
    dv.error = "Value not in the allowed list (for entities: add it to the entities sheet first)."
    ws.add_data_validation(dv)
    dv.add(f"{col_letter}2:{col_letter}{MAX_ROWS}")


def col_letter(ws, name: str) -> str:
    for cell in ws[1]:
        if cell.value == name:
            return cell.column_letter
    raise KeyError(name)


def set_widths(ws, widths: dict[str, float]) -> None:
    for name, w in widths.items():
        ws.column_dimensions[col_letter(ws, name)].width = w


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("knp", help="KWJA output (KNP format)")
    ap.add_argument("text", help="source text that was given to KWJA (one paragraph per line)")
    ap.add_argument("-o", "--out", required=True, help="workbook to create (.xlsx)")
    ap.add_argument("--force", action="store_true", help="overwrite an existing workbook")
    args = ap.parse_args()

    out = Path(args.out)
    if out.exists() and not args.force:
        raise SystemExit(f"{out} already exists. It may contain annotation; use --force to overwrite.")

    corpus = build_corpus(args.knp, args.text)
    for w in corpus.warnings:
        print("WARNING:", w)

    wb = Workbook()

    # README
    ws = wb.active
    ws.title = "README"
    for line in README:
        ws.append([line])
    ws.column_dimensions["A"].width = 120

    # meta
    ws = wb.create_sheet("meta")
    ws.append(["key", "value"])
    meta = [
        ("title", ""), ("author", ""), ("year", ""), ("narration", ""),
        ("base_text", ""), ("transcription", ""), ("annotator", ""),
        ("schema_version", SCHEMA_VERSION), ("kwja_version", corpus.kwja_version),
        ("knp_file", Path(args.knp).name), ("knp_sha1", sha1_of(args.knp)),
        ("text_file", Path(args.text).name), ("text_sha1", sha1_of(args.text)),
    ]
    for row in meta:
        ws.append(list(row))
    style_header(ws, {"value"})
    dv = DataValidation(type="list", formula1='"first,third"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add("B5")
    set_widths(ws, {"key": 18, "value": 60})

    # entities
    ws = wb.create_sheet("entities")
    ws.append(["id", "label", "kind", "note", "members"])
    ws.append(["narrator", "語り手", "exophora", "extradiegetic narrator", ""])
    ws.append(["unspec_person", "不特定:人", "exophora", "generic / unspecified person", ""])
    style_header(ws, {"id", "label", "kind", "note", "members"})
    add_list(ws, '"character,group,exophora,place"', "C")
    set_widths(ws, {"id": 18, "label": 20, "kind": 12, "note": 50, "members": 30})

    # tokens
    ws = wb.create_sheet("tokens")
    tok_cols = ["tid", "sid", "para", "quote", "token", "lemma", "pos",
                "BI", "entity", "type", "subtype", "feature", "no_arg", "note", "kwja_norm"]
    ws.append(tok_cols)
    for t in corpus.tokens:
        ws.append([t.tid, corpus.sents[t.sidx].sid, t.para + 1, t.quote or "", t.surface,
                   t.lemma, f"{t.pos}-{t.subpos}" if t.subpos != "*" else t.pos,
                   "", "", "", "", "", "", "", t.norm if t.norm != t.surface else ""])
        if t.sidx % 2:
            for cell in ws[ws.max_row][:7]:
                cell.fill = BAND_FILL
    style_header(ws, {"BI", "entity", "type", "subtype", "feature", "no_arg", "note"})
    add_list(ws, '"B,I"', col_letter(ws, "BI"))
    add_list(ws, ENT_RANGE, col_letter(ws, "entity"))
    add_list(ws, '"name,np,pron"', col_letter(ws, "type"))
    add_list(ws, '"1st,2nd,3rd,refl,dem"', col_letter(ws, "subtype"))
    add_list(ws, ENT_RANGE, col_letter(ws, "no_arg"))
    set_widths(ws, {"tid": 8, "sid": 6, "para": 5, "quote": 6, "token": 10, "lemma": 10, "pos": 14,
                    "BI": 4, "entity": 14, "type": 7, "subtype": 7, "feature": 12, "no_arg": 12,
                    "note": 30, "kwja_norm": 10})
    ws.column_dimensions[col_letter(ws, "kwja_norm")].hidden = True

    # predicates
    ws = wb.create_sheet("predicates")
    pred_cols = ["pid", "sid", "quote", "head_tid", "predicate", "lemma",
                 "ガ", "ヲ", "ニ", "ガ２", "override", "note", "sentence", "prev_sentence"]
    ws.append(pred_cols)
    wrap = Alignment(wrap_text=False, vertical="top")
    for p in corpus.preds:
        head = corpus.tok_by_id[p.head_tid]
        prev = corpus.sents[p.sidx - 1].text() if p.sidx else ""
        ws.append([p.pid, corpus.sents[p.sidx].sid, head.quote or "", p.head_tid, p.surface, p.lemma,
                   "", "", "", "", "", "", corpus.marked_sentence(p.sidx, p.bp), prev])
        if p.sidx % 2:
            for cell in ws[ws.max_row][:6]:
                cell.fill = BAND_FILL
    style_header(ws, {"ガ", "ヲ", "ニ", "ガ２", "override", "note"})
    for c in ("ガ", "ヲ", "ニ", "ガ２"):
        add_list(ws, ENT_RANGE, col_letter(ws, c))
    set_widths(ws, {"pid": 6, "sid": 6, "quote": 6, "head_tid": 8, "predicate": 16, "lemma": 10,
                    "ガ": 14, "ヲ": 14, "ニ": 14, "ガ２": 14, "override": 16, "note": 30,
                    "sentence": 80, "prev_sentence": 60})
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = wrap

    # quotes
    ws = wb.create_sheet("quotes")
    ws.append(["qid", "first_sid", "last_sid", "text", "who", "toWhom", "note"])
    for q in corpus.quotes:
        ws.append([q.qid, corpus.sents[q.tokens[0].sidx].sid, corpus.sents[q.tokens[-1].sidx].sid,
                   "".join(t.surface for t in q.tokens), "", "", ""])
    style_header(ws, {"who", "toWhom", "note"})
    add_list(ws, ENT_RANGE, "E")
    add_list(ws, ENT_RANGE, "F")
    set_widths(ws, {"qid": 6, "first_sid": 8, "last_sid": 8, "text": 80, "who": 14, "toWhom": 14, "note": 30})

    wb.move_sheet("entities", offset=-1)   # README, entities, meta, tokens, ...
    wb.save(out)

    # KWJA predictions, kept out of the workbook so annotation stays blind
    pred_path = out.with_suffix(".kwja.tsv")
    pred_by_pos = {(p.sidx, p.bp): p.pid for p in corpus.preds}
    with pred_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["sid", "pid", "bp_head_tid", "bp_text", "rel", "target", "target_sid", "target_head_tid"])
        for s in corpus.sents:
            for bp in s.knp.base_phrases:
                for r in bp.rel_tags:
                    head = corpus.bp_head_token(s.idx, bp.index)
                    tgt_sid, tgt_tid = "", ""
                    if r.sid and r.base_phrase_index is not None and r.sid in corpus.sent_by_kwja_sid:
                        ts = corpus.sent_by_kwja_sid[r.sid]
                        tgt_sid = ts.sid
                        tgt_tid = corpus.bp_head_token(ts.idx, r.base_phrase_index).tid
                    w.writerow([s.sid, pred_by_pos.get((s.idx, bp.index), ""), head.tid,
                                "".join(t.surface for t in corpus.bp_tokens(s.idx, bp.index)),
                                r.type, r.target, tgt_sid, tgt_tid])

    print(f"{len(corpus.sents)} sentences, {len(corpus.tokens)} tokens, {len(corpus.preds)} predicates, "
          f"{len(corpus.quotes)} quotes, {corpus.n_paras} paragraphs")
    print(f"Wrote {out}")
    print(f"Wrote {pred_path}  (KWJA's predictions, for evaluation only)")


if __name__ == "__main__":
    main()
