"""Annotation workbook  ->  TEI XML + analysis tables.

Reads the same KNP and source text that kwja2sheet.py used, plus the filled-in
workbook, then
  * validates the annotation and reports problems with sheet/row numbers,
  * computes the category of every filled slot (dep / intra / inter /
    exophora / cata / nomention),
  * writes TEI (inline <s>/<w>/<rs>/<said>, predicate-argument links in
    <standOff>), and
  * writes <out>.pas.tsv and <out>.mentions.tsv for analysis.

Usage:
    uv run python sheet2tei.py data/sangetsuki/sangetsuki.knp data/sangetsuki/sangetsuki.txt data/sangetsuki/sangetsuki_v02.xlsx -o data/sangetsuki/sangetsuki.tei.xml
"""
from __future__ import annotations

import argparse
import csv
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

from litcoref_common import SCHEMA_VERSION, Corpus, Quote, Token, build_corpus, sha1_of

TEI_NS = "http://www.tei-c.org/ns/1.0"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
ET.register_namespace("", TEI_NS)

# sheet headers are NFKC-normalised when read, so ガ２ arrives as ガ2
CASES = {"ガ": "ga", "ヲ": "wo", "ニ": "ni", "ガ2": "ga2"}
CASE_LABELS = {"ga": "ガ格", "wo": "ヲ格", "ni": "ニ格",
               "ga2": "ガ２格 (二重主格: 経験者・所有者)", "no": "ノ格 (bridging)"}
CATEGORIES = ["dep", "intra", "inter", "exophora", "cata", "nomention"]
MENTION_TYPES = {"name": "固有名詞", "np": "名詞句", "pron": "代名詞"}
PRON_SUBTYPES = {"1st": "一人称", "2nd": "二人称", "3rd": "三人称", "refl": "再帰", "dem": "指示詞"}
NP_SUBTYPES = {"dem": "指示詞＋名詞"}
ENTITY_KINDS = {"character", "group", "exophora", "place"}
RESERVED_ID = re.compile(r"^[swmpq]\d")
NCNAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")


def T(tag: str) -> str:
    return f"{{{TEI_NS}}}{tag}"


class Problems:
    def __init__(self):
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, where: str, msg: str):
        self.errors.append(f"{where}: {msg}")

    def warn(self, where: str, msg: str):
        self.warnings.append(f"{where}: {msg}")


def read_rows(ws) -> list[tuple[int, dict]]:
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    header = [unicodedata.normalize("NFKC", str(h)).strip() if h is not None else "" for h in rows[0]]
    out = []
    for n, r in enumerate(rows[1:], start=2):
        d = {h: ("" if v is None else str(v).strip()) for h, v in zip(header, r) if h}
        if any(d.values()):
            out.append((n, d))
    return out


@dataclass
class Entity:
    id: str
    label: str
    kind: str
    note: str
    members: list[str] = field(default_factory=list)


@dataclass
class Mention:
    mid: str
    tokens: list[Token]
    entity: str
    type: str
    subtype: str
    feature: str

    @property
    def sidx(self) -> int:
        return self.tokens[0].sidx

    @property
    def head_bp(self) -> int:   # Japanese is head-final: the last token's base phrase
        return self.tokens[-1].bp


@dataclass
class Slot:
    key: str            # p12-ga
    pid: str
    case: str           # ga / wo / ni / no
    sidx: int
    bp: int
    head_tid: str
    surface: str
    entity: str
    category: str = ""
    mention: Mention | None = None
    dist: int | None = None
    overridden: bool = False


# --------------------------------------------------------------- reading

def read_entities(wb, P: Problems) -> dict[str, Entity]:
    ents: dict[str, Entity] = {}
    for n, r in read_rows(wb["entities"]):
        where = f"entities row {n}"
        eid, kind = r.get("id", ""), r.get("kind", "") or "character"
        if not eid:
            P.error(where, "missing id"); continue
        if not NCNAME.match(eid):
            P.error(where, f"id {eid!r} must be ASCII letters/digits/_ and start with a letter"); continue
        if RESERVED_ID.match(eid):
            P.error(where, f"id {eid!r} clashes with generated ids (s1, w1, m1, p1, q1)"); continue
        if eid in ents:
            P.error(where, f"duplicate id {eid!r}"); continue
        if kind not in ENTITY_KINDS:
            P.error(where, f"kind {kind!r} not in {sorted(ENTITY_KINDS)}"); continue
        members = [x for x in re.split(r"[\s,、+＋]+", r.get("members", "")) if x]
        if members:
            kind = "group"
        ents[eid] = Entity(eid, r.get("label", "") or eid, kind, r.get("note", ""), members)
    for e in ents.values():
        if e.kind == "group" and not e.members:
            continue    # an unnamed plural group (供廻り) is fine without members
        for x in e.members:
            if x not in ents:
                P.error(f"entities {e.id}", f"member {x!r} is not in entities")
            elif ents[x].kind not in ("character", "group"):
                P.error(f"entities {e.id}", f"member {x!r} is {ents[x].kind}, not a character")
    return ents


def read_meta(wb) -> dict[str, str]:
    return {r["key"]: r.get("value", "") for _, r in read_rows(wb["meta"]) if r.get("key")}


def apply_quote_column(wb, corpus: Corpus, P: Problems) -> None:
    """Take quotations from the tokens sheet's quote column instead of the 「」 detection.
    """
    rows = {r["tid"]: r for _, r in read_rows(wb["tokens"]) if r.get("tid")}
    if not any("quote" in r for r in rows.values()):
        return                                    # sheet without the column: keep 「」 detection
    by_q: dict[str, list] = {}
    for t in corpus.tokens:
        t.quote = rows.get(t.tid, {}).get("quote") or None
        if t.quote:
            by_q.setdefault(t.quote, []).append(t)
    for qid, toks in by_q.items():
        gaps = [t.tid for a, t in zip(toks, toks[1:]) if t.gidx != a.gidx + 1]
        if gaps:
            P.error(f"tokens, quote {qid}", f"not one continuous run of tokens (resumes at {', '.join(gaps[:5])}); "
                                            "use a separate id for each part")
    corpus.quotes = [Quote(qid=q, tokens=toks) for q, toks in by_q.items()]


def read_quotes(wb, corpus: Corpus, ents, P: Problems) -> dict[str, dict]:
    known = {q.qid for q in corpus.quotes}
    out = {}
    for n, r in read_rows(wb["quotes"]):
        qid = r.get("qid", "")
        if qid not in known:
            P.warn(f"quotes row {n}", f"qid {qid!r} is not on any token (quote column); row ignored"); continue
        for k in ("who", "toWhom"):
            if r.get(k) and r[k] not in ents:
                P.error(f"quotes row {n}", f"{k} {r[k]!r} is not in entities")
                r[k] = ""
        out[qid] = r
    return out


def read_mentions(wb, corpus: Corpus, ents, P: Problems):
    rows = {r["tid"]: (n, r) for n, r in read_rows(wb["tokens"]) if r.get("tid")}
    mentions: list[Mention] = []
    bridging: list[tuple[Token, str, int]] = []
    cur: Mention | None = None
    for t in corpus.tokens:
        n, r = rows.get(t.tid, (None, {}))
        where = f"tokens row {n} ({t.tid} {t.surface})"
        if n is not None and r.get("token") and r["token"] != t.surface:
            P.error(where, f"token text {r['token']!r} differs from source {t.surface!r}; "
                           "was the sheet edited or generated from another file?")
        bi, ent = r.get("BI", "").upper(), r.get("entity", "")
        if r.get("no_arg"):
            if r["no_arg"] in ents:
                bridging.append((t, r["no_arg"], n))
            else:
                P.error(where, f"no_arg {r['no_arg']!r} is not in entities")
        if bi == "I":
            if cur is None or cur.tokens[-1].gidx != t.gidx - 1:
                P.error(where, "I without a preceding B"); cur = None; continue
            if t.sidx != cur.sidx or t.quote != cur.tokens[0].quote:
                P.error(where, "mention crosses a sentence or quotation boundary"); cur = None; continue
            if ent and ent != cur.entity:
                P.warn(where, f"I token has entity {ent!r} but mention started as {cur.entity!r}; keeping {cur.entity!r}")
            cur.tokens.append(t)
            continue
        cur = None
        if bi == "B" or (not bi and ent):
            mtype, sub, feat = r.get("type", ""), r.get("subtype", ""), r.get("feature", "")
            if not ent:
                P.error(where, "B without entity"); continue
            if ent not in ents:
                P.error(where, f"entity {ent!r} is not in entities"); continue
            if mtype not in MENTION_TYPES and mtype != "det":
                P.error(where, f"type {mtype!r} must be one of {list(MENTION_TYPES)}"); continue
            if mtype == "pron" and sub not in PRON_SUBTYPES:
                P.error(where, f"pronoun needs subtype {list(PRON_SUBTYPES)}"); continue
            if mtype == "np" and sub and sub not in NP_SUBTYPES:
                P.warn(where, f"subtype {sub!r} ignored for np (only 'dem')"); sub = ""
            if mtype in ("name", "det") and sub:
                P.warn(where, f"subtype {sub!r} ignored for type {mtype!r}"); sub = ""
            if ents[ent].kind == "exophora":
                P.warn(where, f"overt mention linked to {ent!r}: generic or non-specific NPs are not "
                              "mentions; exophora entities are for zero slots only")
            if feat and not NCNAME.match(feat):
                P.error(where, f"feature {feat!r} must be a single ASCII word"); feat = ""
            cur = Mention(f"m{len(mentions) + 1}", [t], ent, mtype, sub, feat)
            mentions.append(cur)
        elif bi:
            P.error(where, f"BI must be B or I, got {bi!r}")

    # type "det" from older workbooks: a lone demonstrative -> pron/dem, demonstrative + noun -> np/dem
    for m in mentions:
        if m.type != "det":
            continue
        if len(m.tokens) > 1:
            m.type, m.subtype = "np", "dem"
        else:
            m.type, m.subtype = "pron", "dem"
            if m.tokens[0].subpos == "連体詞形態指示詞":
                P.warn(f"{m.tokens[0].tid} {m.tokens[0].surface}",
                       "adnominal demonstrative annotated alone: consider no_arg on the noun it modifies instead")
    return mentions, bridging


OVERRIDE = re.compile(r"(ガ[２2]?|[ヲニノ])\s*[=:＝：]\s*([a-z]+)")


def read_slots(wb, corpus: Corpus, ents, bridging, P: Problems) -> list[Slot]:
    preds = {p.pid: p for p in corpus.preds}
    slots: list[Slot] = []
    extra = 0
    for n, r in read_rows(wb["predicates"]):
        where = f"predicates row {n}"
        pid = r.get("pid", "")
        if pid:
            if pid not in preds:
                P.error(where, f"unknown pid {pid!r}"); continue
            p = preds[pid]
            sidx, bp, head_tid, surface = p.sidx, p.bp, p.head_tid, p.surface
        else:
            if not any(r.get(c) for c in CASES):
                continue
            tid = r.get("head_tid", "")
            if tid not in corpus.tok_by_id:
                P.error(where, "added predicate needs a valid head_tid"); continue
            extra += 1
            t = corpus.tok_by_id[tid]
            pid = f"px{extra}"
            sidx, bp, head_tid = t.sidx, t.bp, tid
            surface = "".join(x.surface for x in corpus.bp_tokens(sidx, bp) if not x.is_punct)
        overrides = {}
        for case_ja, cat in OVERRIDE.findall(r.get("override", "")):
            if cat not in CATEGORIES:
                P.error(where, f"override category {cat!r} must be one of {CATEGORIES}")
            else:
                overrides[CASES.get(unicodedata.normalize("NFKC", case_ja), "no")] = cat
        if r.get("override") and not OVERRIDE.findall(r["override"]):
            P.error(where, f"could not read override {r['override']!r} (use e.g. ガ=inter)")
        for case_ja, case in CASES.items():
            ent = r.get(case_ja, "")
            if not ent:
                if case in overrides:
                    P.warn(where, f"override for empty slot {case_ja} ignored")
                continue
            if ent not in ents:
                P.error(where, f"{case_ja} {ent!r} is not in entities"); continue
            s = Slot(f"{pid}-{case}", pid, case, sidx, bp, head_tid, surface, ent)
            if case in overrides:
                s.category, s.overridden = overrides[case], True
            slots.append(s)

    for i, (t, ent, n) in enumerate(bridging, start=1):
        surface = "".join(x.surface for x in corpus.bp_tokens(t.sidx, t.bp) if not x.is_punct)
        slots.append(Slot(f"b{i}-no", f"b{i}", "no", t.sidx, t.bp, t.tid, surface, ent))
    return slots


# --------------------------------------------------------------- categories

def categorize(corpus: Corpus, slots, mentions, ents) -> None:
    """Category of each filled slot.

    A group entity with members counts as mentioned where the group itself is
    mentioned, or where all of its members are (袁傪と李徴, or 余 ... エリス).
    """
    by_entity: dict[str, list[Mention]] = defaultdict(list)
    for m in mentions:
        by_entity[m.entity].append(m)

    def before(m: Mention, sidx: int, gidx: int) -> bool:
        return m.sidx < sidx or (m.sidx == sidx and m.tokens[-1].gidx < gidx)

    for s in slots:
        e = ents[s.entity]
        own = by_entity.get(s.entity, [])
        parts = [by_entity.get(x, []) for x in e.members]
        head = corpus.tok_by_id[s.head_tid]
        bp = corpus.sents[s.sidx].knp.base_phrases[s.bp]
        neighbours = {c.index for c in bp.children}
        if bp.parent is not None:
            neighbours.add(bp.parent.index)     # head noun of a relative clause

        def is_dep(m):
            return m.sidx == s.sidx and m.head_bp in neighbours

        dep = [m for m in own if is_dep(m)]
        if dep:
            s.mention = dep[0]
        members_dep = bool(parts) and all(any(is_dep(m) for m in ms) for ms in parts)
        in_sent = any(m.sidx == s.sidx for m in own) or (
            bool(parts) and all(any(m.sidx == s.sidx for m in ms) for ms in parts))

        last = [max(m.sidx for m in own if before(m, s.sidx, head.gidx))] \
            if any(before(m, s.sidx, head.gidx) for m in own) else []
        if parts and all(any(before(m, s.sidx, head.gidx) for m in ms) for ms in parts):
            last.append(min(max(m.sidx for m in ms if before(m, s.sidx, head.gidx)) for ms in parts))
        s.dist = s.sidx - max(last) if last else None
        later = own or any(parts)

        if s.overridden:
            continue
        if e.kind == "exophora":
            s.category = "exophora"
        elif dep or members_dep:
            s.category = "dep"
        elif in_sent:
            s.category = "intra"
        elif last:
            s.category = "inter"
        elif later:
            s.category = "cata"
        else:
            s.category = "nomention"


# --------------------------------------------------------------- TEI

def sub(parent, tag, text=None, **attrs):
    el = ET.SubElement(parent, T(tag))
    for k, v in attrs.items():
        if v not in (None, ""):
            el.set(XML_ID if k == "xml_id" else k, str(v))
    if text is not None:
        el.text = text
    return el


def build_header(tei, meta, ents, mentions, corpus: Corpus, knp_path, text_path):
    h = sub(tei, "teiHeader")
    fd = sub(h, "fileDesc")
    ts = sub(fd, "titleStmt")
    sub(ts, "title", meta.get("title") or Path(text_path).stem)
    if meta.get("author"):
        sub(ts, "author", meta["author"])
    if meta.get("annotator"):
        rs = sub(ts, "respStmt")
        sub(rs, "resp", "reference and zero anaphora annotation")
        sub(rs, "name", meta["annotator"])
    ps = sub(fd, "publicationStmt")
    sub(ps, "p", "Released under CC BY 4.0 as part of litcoref v0.1 (DOI: https://doi.org/10.5281/zenodo.24683865). Annotation schema v" + SCHEMA_VERSION + ".")
    sd = sub(fd, "sourceDesc")
    bibl = sub(sd, "bibl")
    if meta.get("author"):
        sub(bibl, "author", meta["author"])
    sub(bibl, "title", meta.get("title") or Path(text_path).stem)
    if meta.get("year"):
        sub(bibl, "date", meta["year"])
    if meta.get("base_text"):
        sub(bibl, "note", meta["base_text"], type="baseText")
    if meta.get("transcription"):
        sub(bibl, "note", meta["transcription"], type="transcription")

    ed = sub(h, "encodingDesc")
    ap = sub(ed, "appInfo")
    app = sub(ap, "application", ident="KWJA", version=corpus.kwja_version)
    sub(app, "label", "KWJA")
    sub(app, "desc", "Tokenisation, base phrases (基本句), dependencies and predicate detection.")
    edd = sub(ed, "editorialDecl")
    sub(edd, "p", "Surface forms are restored from the source text; where KWJA's NFKC-normalised "
                  "form differs it is recorded in @norm. Words are <w>, punctuation <pc>. "
                  f"Inputs: {Path(knp_path).name} ({sha1_of(knp_path)}), "
                  f"{Path(text_path).name} ({sha1_of(text_path)}).")
    cd = sub(ed, "classDecl")

    tx = sub(cd, "taxonomy", xml_id="mentionType")
    sub(tx, "desc", "Values of rs/@type; for pronouns rs/@subtype gives person.")
    for k, v in MENTION_TYPES.items():
        c = sub(tx, "category", xml_id=f"mt.{k}")
        sub(c, "catDesc", f"{k}: {v}")
        if k == "pron":
            for sk, sv in PRON_SUBTYPES.items():
                cc = sub(c, "category", xml_id=f"mt.pron.{sk}")
                sub(cc, "catDesc", f"{sk}: {sv}")
        if k == "np":
            for sk, sv in NP_SUBTYPES.items():
                cc = sub(c, "category", xml_id=f"mt.np.{sk}")
                sub(cc, "catDesc", f"{sk}: {sv}")

    tx = sub(cd, "taxonomy", xml_id="argRelation")
    sub(tx, "desc", "Values of link/@type in the predicate-argument linkGrp (surface case of the predicate).")
    for k, v in CASE_LABELS.items():
        c = sub(tx, "category", xml_id=f"rel.{k}")
        sub(c, "catDesc", f"{k}: {v}")

    tx = sub(cd, "taxonomy", xml_id="argCategory")
    sub(tx, "desc", "Values of link/@subtype, computed from KWJA's dependencies and sentence boundaries.")
    descs = {
        "dep": "overt argument in a direct dependency with the predicate; second target is the mention",
        "intra": "zero; the entity is mentioned elsewhere in the same sentence",
        "inter": "zero; nearest overt mention in a preceding sentence",
        "exophora": "zero; referent outside the story world (narrator, generic person)",
        "cata": "zero; the entity is mentioned only later",
        "nomention": "zero; the entity has no overt mention",
    }
    for k, v in descs.items():
        c = sub(tx, "category", xml_id=f"cat.{k}")
        sub(c, "catDesc", f"{k}: {v}")

    feats = sorted({m.feature for m in mentions if m.feature})
    if feats:
        tx = sub(cd, "taxonomy", xml_id="mentionFeature")
        for f in feats:
            c = sub(tx, "category", xml_id=f"feat.{f}")
            sub(c, "catDesc", f)

    tx = sub(cd, "taxonomy", xml_id="narration")
    for k, v in {"first": "一人称の語り", "third": "三人称の語り"}.items():
        c = sub(tx, "category", xml_id=f"narr.{k}")
        sub(c, "catDesc", v)

    pd = sub(h, "profileDesc")
    pd_part = sub(pd, "particDesc")
    lp = sub(pd_part, "listPerson")
    for e in ents.values():
        if e.kind in ("character", "exophora", "group"):
            tag = "personGrp" if e.kind == "group" else "person"
            p = sub(lp, tag, xml_id=e.id, role="exophora" if e.kind == "exophora" else None)
            sub(p, "persName", e.label)
            if e.note:
                sub(p, "note", e.note)
    groups = [e for e in ents.values() if e.members]
    if groups:
        lr = sub(lp, "listRelation")
        for e in groups:
            sub(lr, "relation", name="hasMember", active=f"#{e.id}",
                passive=" ".join(f"#{x}" for x in e.members))
    places = [e for e in ents.values() if e.kind == "place"]
    if places:
        sdesc = sub(pd, "settingDesc")
        lpl = sub(sdesc, "listPlace")
        for e in places:
            p = sub(lpl, "place", xml_id=e.id)
            sub(p, "placeName", e.label)
    if meta.get("narration") in ("first", "third"):
        tc = sub(pd, "textClass")
        sub(tc, "catRef", target=f"#narr.{meta['narration']}")


def build_text(tei, corpus: Corpus, mentions, quotes_info):
    mention_of = {t.gidx: m for m in mentions for t in m.tokens}
    frag_count = Counter()
    frags_by_q: dict[str, list[ET.Element]] = defaultdict(list)

    body = sub(sub(tei, "text"), "body")
    p_el, cur_para = None, None
    for s in corpus.sents:
        if s.para != cur_para:
            p_el, cur_para = sub(body, "p", n=s.para + 1), s.para
        s_el = sub(p_el, "s", xml_id=s.sid)
        said, rs, cur_q, cur_m = None, None, None, None
        for t in s.tokens:
            m = mention_of.get(t.gidx)
            if t.quote != cur_q:
                said, rs, cur_m = None, None, None
                if t.quote:
                    frag_count[t.quote] += 1
                    info = quotes_info.get(t.quote, {})
                    q0 = next(q for q in corpus.quotes if q.qid == t.quote).tokens[0]
                    said = sub(s_el, "said", direct="true", rend=None if q0.surface == "「" else "unmarked",
                               who=f"#{info['who']}" if info.get("who") else None,
                               toWhom=f"#{info['toWhom']}" if info.get("toWhom") else None)
                    frags_by_q[t.quote].append(said)
                cur_q = t.quote
            container = said if said is not None else s_el
            if m is not cur_m:
                rs = None
                if m is not None:
                    rs = sub(container, "rs", xml_id=m.mid, ref=f"#{m.entity}", type=m.type,
                             subtype=m.subtype or None, ana=f"#feat.{m.feature}" if m.feature else None)
                cur_m = m
            parent = rs if rs is not None else container
            if t.is_punct:
                sub(parent, "pc", t.surface, xml_id=t.tid, norm=t.norm if t.norm != t.surface else None)
            else:
                sub(parent, "w", t.surface, xml_id=t.tid, lemma=t.lemma,
                    pos=f"{t.pos}-{t.subpos}" if t.subpos != "*" else t.pos,
                    norm=t.norm if t.norm != t.surface else None)

    # ids and @next/@prev for quotations split across sentences
    for qid, frs in frags_by_q.items():
        ids = [qid] if len(frs) == 1 else [f"{qid}.{i + 1}" for i in range(len(frs))]
        for i, el in enumerate(frs):
            el.set(XML_ID, ids[i])
            if i + 1 < len(frs):
                el.set("next", f"#{ids[i + 1]}")
            if i > 0:
                el.set("prev", f"#{ids[i - 1]}")


def build_standoff(tei, slots):
    so = sub(tei, "standOff")
    groups = {"pas": [s for s in slots if s.case != "no"], "bridging": [s for s in slots if s.case == "no"]}
    for gtype, items in groups.items():
        if not items:
            continue
        lg = sub(so, "linkGrp", type=gtype)
        for s in items:
            second = s.mention.mid if (s.category == "dep" and s.mention) else s.entity
            sub(lg, "link", xml_id=s.key, type=s.case, subtype=s.category,
                target=f"#{s.head_tid} #{second}")


# --------------------------------------------------------------- tables

def write_tables(out: Path, corpus: Corpus, slots, mentions, quotes_info):
    def speaker(tok):
        return quotes_info.get(tok.quote, {}).get("who", "") if tok.quote else ""

    with out.with_suffix(".pas.tsv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["key", "pid", "sid", "para", "predicate", "lemma", "case", "entity", "category",
                    "overridden", "dist_sent", "in_quote", "speaker"])
        for s in slots:
            head = corpus.tok_by_id[s.head_tid]
            w.writerow([s.key, s.pid, corpus.sents[s.sidx].sid, head.para + 1, s.surface, head.lemma,
                        s.case, s.entity, s.category, int(s.overridden),
                        "" if s.dist is None else s.dist, int(bool(head.quote)), speaker(head)])

    with out.with_suffix(".mentions.tsv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["mid", "sid", "para", "text", "entity", "type", "subtype", "feature", "in_quote", "speaker"])
        for m in mentions:
            t0 = m.tokens[0]
            w.writerow([m.mid, corpus.sents[m.sidx].sid, t0.para + 1, "".join(t.surface for t in m.tokens),
                        m.entity, m.type, m.subtype, m.feature, int(bool(t0.quote)), speaker(t0)])


# --------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("knp")
    ap.add_argument("text")
    ap.add_argument("sheet")
    ap.add_argument("-o", "--out", required=True, help="TEI file to write (.xml)")
    ap.add_argument("--allow-errors", action="store_true", help="write output even if validation fails")
    args = ap.parse_args()

    P = Problems()
    corpus = build_corpus(args.knp, args.text)
    for w in corpus.warnings:
        P.warn("alignment", w)

    wb = load_workbook(args.sheet, data_only=True)
    meta = read_meta(wb)
    for key, path in (("knp_sha1", args.knp), ("text_sha1", args.text)):
        if meta.get(key) and meta[key] != sha1_of(path):
            P.error("meta", f"{Path(path).name} has changed since the workbook was created "
                            "(ids may no longer match the annotation)")

    ents = read_entities(wb, P)
    apply_quote_column(wb, corpus, P)
    quotes_info = read_quotes(wb, corpus, ents, P)
    mentions, bridging = read_mentions(wb, corpus, ents, P)
    slots = read_slots(wb, corpus, ents, bridging, P)
    categorize(corpus, slots, mentions, ents)

    for s in slots:
        if s.category == "dep" and s.mention is None:
            P.warn(f"{s.key}", "overridden to dep but no overt mention of the entity depends on the predicate")

    for w in P.warnings:
        print("WARNING:", w)
    for e in P.errors:
        print("ERROR:", e)
    if P.errors and not args.allow_errors:
        raise SystemExit(f"\n{len(P.errors)} error(s); nothing written. Fix them, or use --allow-errors.")

    tei = ET.Element(T("TEI"))
    tei.set(XML_LANG, "ja")
    build_header(tei, meta, ents, mentions, corpus, args.knp, args.text)
    build_text(tei, corpus, mentions, quotes_info)
    build_standoff(tei, slots)

    out = Path(args.out)
    tree = ET.ElementTree(tei)
    tree.write(out, encoding="utf-8", xml_declaration=True)
    write_tables(out, corpus, slots, mentions, quotes_info)

    print(f"\n{len(mentions)} mentions, {sum(s.case != 'no' for s in slots)} argument slots, "
          f"{sum(s.case == 'no' for s in slots)} bridging links")
    table = Counter((s.case, s.category) for s in slots)
    cases = [c for c in ("ga", "wo", "ni", "ga2", "no") if any(k[0] == c for k in table)]
    print("        " + "".join(f"{c:>10}" for c in CATEGORIES))
    for c in cases:
        print(f"{c:>8}" + "".join(f"{table[(c, k)]:>10}" for k in CATEGORIES))
    print(f"\nWrote {out}, {out.with_suffix('.pas.tsv').name}, {out.with_suffix('.mentions.tsv').name}")


if __name__ == "__main__":
    main()
