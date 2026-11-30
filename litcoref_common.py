"""Shared loading and alignment code for the literary coreference pipeline.

Reads KWJA's KNP output together with the original source text, restores the
original surface forms (KWJA applies NFKC normalisation), assigns stable ids
(s1, w1, p1, q1) and detects quotations (「」).

Both kwja2sheet.py and sheet2tei.py call build_corpus() on the same two input
files, so the ids they produce always agree.
"""
from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from rhoknp import Document, Sentence

logging.getLogger("rhoknp").setLevel(logging.ERROR)

SCHEMA_VERSION = "0.2"
QUOTE_OPEN, QUOTE_CLOSE = "「", "」"

# KWJA's own normalisation (kwja/utils/normalization.py, kwja 2.5.1):
# NFKC, then a few replacements, and control characters deleted.
_DROPPED = [*range(32), *range(127, 160), 5760, 8232, 8233]
_KWJA_TABLE = str.maketrans('"#▁', "”＃▂", "".join(chr(i) for i in _DROPPED))


def kwja_normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_KWJA_TABLE)


def read_text_any(path: str | Path) -> str:
    """Read UTF-8, UTF-8 with BOM, or UTF-16 (what PowerShell's `>` writes)."""
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp932")


def sha1_of(path: str | Path) -> str:
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()[:12]


@dataclass
class Token:
    tid: str            # w1, w2, ...
    gidx: int           # global position, 0-based
    sidx: int           # sentence index, 0-based
    midx: int           # morpheme index within the sentence
    bp: int             # base phrase (基本句) index within the sentence
    surface: str        # original characters from the source text
    norm: str           # KWJA's (normalised) surface
    lemma: str
    pos: str
    subpos: str
    para: int = 0       # paragraph index, 0-based
    quote: str | None = None   # q1, q2, ... if inside 「」

    @property
    def is_punct(self) -> bool:
        return self.pos == "特殊"


@dataclass
class Sent:
    sid: str            # s1, s2, ...
    idx: int
    kwja_sid: str
    knp: Sentence
    tokens: list[Token] = field(default_factory=list)

    @property
    def para(self) -> int:
        return self.tokens[0].para if self.tokens else 0

    def text(self) -> str:
        return "".join(t.surface for t in self.tokens)


@dataclass
class Pred:
    pid: str            # p1, p2, ...
    sidx: int
    bp: int
    head_tid: str
    surface: str
    lemma: str


@dataclass
class Quote:
    qid: str
    tokens: list[Token] = field(default_factory=list)


@dataclass
class Corpus:
    sents: list[Sent]
    tokens: list[Token]
    preds: list[Pred]
    quotes: list[Quote]
    n_paras: int
    kwja_version: str
    warnings: list[str]

    def __post_init__(self):
        self.tok_by_id = {t.tid: t for t in self.tokens}
        self.sent_by_kwja_sid = {s.kwja_sid: s for s in self.sents}

    def bp_tokens(self, sidx: int, bp: int) -> list[Token]:
        return [t for t in self.sents[sidx].tokens if t.bp == bp]

    def bp_head_token(self, sidx: int, bp: int) -> Token:
        head = self.sents[sidx].knp.base_phrases[bp].head
        return self.sents[sidx].tokens[head.index]

    def marked_sentence(self, sidx: int, bp: int) -> str:
        """Sentence text with the given base phrase wrapped in 【】."""
        out, inside = [], False
        for t in self.sents[sidx].tokens:
            if t.bp == bp and not inside:
                out.append("【"); inside = True
            elif t.bp != bp and inside:
                out.append("】"); inside = False
            out.append(t.surface)
        if inside:
            out.append("】")
        return "".join(out)


# ----------------------------------------------------------------- loading

def _load_sentences(knp_path: str | Path) -> tuple[list[Sentence], str]:
    """Split KWJA output into documents by doc id and parse each with rhoknp."""
    text = read_text_any(knp_path)
    blocks, buf = [], []
    for line in text.splitlines():
        if line.strip() == "EOD":
            continue
        buf.append(line)
        if line.strip() == "EOS":
            blocks.append("\n".join(buf) + "\n")
            buf = []
    if not blocks:
        raise SystemExit(f"No sentences found in {knp_path}. Is it KWJA/KNP output?")

    version = "unknown"
    groups: list[tuple[str, list[str]]] = []
    for blk in blocks:
        m = re.search(r"# S-ID:(\S+)(.*)", blk)
        if not m:
            raise SystemExit("A sentence without '# S-ID:' was found in the KNP file.")
        vm = re.search(r"kwja:(\S+)", m.group(2))
        if vm:
            version = vm.group(1)
        doc_id = m.group(1).rsplit("-", 1)[0]
        if groups and groups[-1][0] == doc_id:
            groups[-1][1].append(blk)
        else:
            groups.append((doc_id, [blk]))

    sentences: list[Sentence] = []
    for _, blks in groups:
        sentences.extend(Document.from_knp("".join(blks)).sentences)
    return sentences, version


def _source_chars(text: str) -> tuple[list[tuple[str, str, int]], int]:
    """Original characters as (orig, kwja-normalised, paragraph) triples.

    Paragraphs are non-empty lines of the source file.
    """
    chars, para = [], -1
    for line in text.splitlines():
        if not line.strip():
            continue
        para += 1
        for c in line:
            chars.append((c, kwja_normalize(c), para))
    return chars, para + 1


def _align(tokens: list[Token], chars, warnings: list[str]) -> None:
    """Restore original surfaces and paragraph numbers for every token."""
    i = 0                     # index into chars
    pending = ""              # leftover expansion of a char split across tokens
    for t in tokens:
        target, got, orig = t.norm, "", []
        start_para = None
        if pending:
            got, pending = pending, ""
        while len(got) < len(target) and i < len(chars):
            oc, nc, p = chars[i]
            # skip source whitespace KWJA did not tokenise
            if not got and nc.strip() == "" and target.strip() != "":
                i += 1
                continue
            got += nc
            orig.append(oc)
            if start_para is None:
                start_para = p
            i += 1
        if got.startswith(target):
            pending = got[len(target):]
            t.surface = "".join(orig) if orig else t.norm
            t.para = start_para if start_para is not None else (tokens[t.gidx - 1].para if t.gidx else 0)
        else:
            warnings.append(f"Alignment lost at {t.tid} ({t.norm!r} vs source {got!r}); "
                            "remaining tokens keep KWJA's surface. Check the source text matches the KNP input.")
            for rest in tokens[t.gidx:]:
                rest.surface = rest.norm
                rest.para = tokens[t.gidx - 1].para if t.gidx else 0
            return


def build_corpus(knp_path: str | Path, text_path: str | Path) -> Corpus:
    warnings: list[str] = []
    knp_sents, version = _load_sentences(knp_path)

    sents: list[Sent] = []
    tokens: list[Token] = []
    for sidx, ks in enumerate(knp_sents):
        s = Sent(sid=f"s{sidx + 1}", idx=sidx, kwja_sid=ks.sid, knp=ks)
        for m in ks.morphemes:
            t = Token(tid=f"w{len(tokens) + 1}", gidx=len(tokens), sidx=sidx, midx=m.index,
                      bp=m.base_phrase.index, surface=m.text, norm=m.text,
                      lemma=m.lemma, pos=m.pos, subpos=m.subpos)
            s.tokens.append(t)
            tokens.append(t)
        sents.append(s)

    chars, n_paras = _source_chars(read_text_any(text_path))
    _align(tokens, chars, warnings)

    # quotations: 「」 with nesting, may span sentences
    quotes: list[Quote] = []
    depth, current = 0, None
    for t in tokens:
        if t.surface == QUOTE_OPEN:
            if depth == 0:
                current = Quote(qid=f"q{len(quotes) + 1}")
                quotes.append(current)
            depth += 1
        if current is not None:
            t.quote = current.qid
            current.tokens.append(t)
        if t.surface == QUOTE_CLOSE:
            if depth == 0:
                warnings.append(f"Unmatched 」 at {t.tid}.")
            else:
                depth -= 1
                if depth == 0:
                    current = None
    if depth:
        warnings.append(f"Unclosed 「 in quote {current.qid if current else '?'}.")

    # predicates: base phrases KWJA marked as 用言
    preds: list[Pred] = []
    for s in sents:
        for bp in s.knp.base_phrases:
            if "用言" in bp.features:
                head = s.tokens[bp.head.index]
                preds.append(Pred(pid=f"p{len(preds) + 1}", sidx=s.idx, bp=bp.index,
                                  head_tid=head.tid,
                                  surface="".join(t.surface for t in s.tokens
                                                  if t.bp == bp.index and not t.is_punct),
                                  lemma=head.lemma))

    return Corpus(sents, tokens, preds, quotes, n_paras, version, warnings)
