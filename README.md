# litcoref: characters and zero arguments in literary Japanese

A pilot corpus and pipeline for annotating coreference and predicate–argument
structure, including omitted ("zero") arguments, in literary Japanese, and for
evaluating parsers and large language models on the same task.

- **Corpus:** 『山月記』 (Nakajima Atsushi, 1942; whole text) and the opening of
  『舞姫』 (Mori Ōgai, 1890), annotated for characters, their mentions, the
  ガ / ヲ / ニ / ガ２ arguments of every predicate, and direct speech. Available
  as annotation workbooks (.xlsx) and TEI.
- **Guidelines:** [GUIDELINES.md](GUIDELINES.md) (schema v0.2).
- **Pipeline:** KWJA output → annotation workbook → TEI and analysis tables.
- **Evaluation:** slot-level scoring of KWJA and of LLMs (local through Ollama,
  commercial through LiteLLM), with the prompts and model outputs used.

Archived release: https://doi.org/10.5281/zenodo.24684970

## Repository layout

```
litcoref_common.py   shared loading and alignment code
kwja2sheet.py        KWJA output → annotation workbook
sheet2tei.py         workbook → TEI + .pas.tsv + .mentions.tsv (validates first)
llm_predict.py       ask an LLM to fill the argument slots
evaluate.py          score KWJA and LLM predictions against the gold annotation
prompts/             prompt templates (a: plain language; b: linguistic terminology)
data/<text>/         source text, KWJA output, workbook, TEI, synopsis, entity notes
runs/<text>/         model predictions (.tsv) and request logs (.jsonl)
```

## Requirements

Python 3.12 and [uv](https://docs.astral.sh/uv/). In the project folder:

```
uv sync
```

This installs KWJA, rhoknp, openpyxl and LiteLLM from `pyproject.toml` /
`uv.lock`. On Windows, set `PYTHONUTF8=1`: KWJA opens its input with the system
encoding otherwise. LLM runs additionally need [Ollama](https://ollama.com) or
an API key (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`).

## 1. Run KWJA

The source text has one paragraph per line, without ruby markup; blank lines
are allowed.

```
uv run kwja --filename sangetsuki.txt > sangetsuki.knp
```

KWJA treats the whole file as one document unless a line contains only `EOD`.
Keep it as one document: zero anaphora is resolved only within a document.

## 2. Create the annotation workbook

```
uv run python kwja2sheet.py sangetsuki.knp sangetsuki.txt -o sangetsuki.xlsx
```

The workbook contains KWJA's tokens and predicate list but none of its argument
or coreference predictions, which go to `sangetsuki.kwja.tsv`, so annotation is
blind. All ids (`s1`, `w1`, `p1`, `q1`) derive from the text and KWJA output, so
those two files must not change afterwards; `sheet2tei.py` checks their hashes.

KWJA normalises text with NFKC (`！` → `!`, `…` → `...`, some older character
forms). The scripts restore the original characters from the source text and
keep KWJA's form in a hidden column and in TEI `@norm`.

## 3. Annotate

Rules are in [GUIDELINES.md](GUIDELINES.md); the workbook's README sheet
summarises the columns.

| sheet | content |
|---|---|
| entities | one row per character or group: id, label, kind, Japanese note, members |
| meta | title, author, year, narration (first/third), base text, transcription source |
| tokens | mentions (`BI`, entity, type, subtype, feature), ノ-arguments (`no_arg`), quotation ids (`quote`) |
| predicates | the entity filling ガ / ヲ / ニ / ガ２; `override` to correct a computed category |
| quotes | speaker (`who`) and addressee (`toWhom`) of each quotation |

**Quotations.** The `quote` column of the tokens sheet starts with the
quotations found from 「」 (q1, q2, …) and is the reference for the conversion:
- for speech without 「」, put a new id (e.g. `q101`) on all of its tokens and
  add a row with that id to the quotes sheet;
- for 「」 that is not speech, clear its cells.

A quotation is one continuous run of tokens and may span sentences and
paragraphs.

Sheets can be sorted and filtered: rows are matched back by id. A predicate
KWJA missed is added as a row with an empty `pid` and `head_tid` set to the id
of its head token.

## 4. Convert to TEI

```
uv run python sheet2tei.py sangetsuki.knp sangetsuki.txt sangetsuki.xlsx -o sangetsuki.tei.xml
```

The converter validates the workbook first and writes nothing while there are
errors, which it reports with sheet and row numbers. It also writes
`sangetsuki.tei.pas.tsv` (one row per filled slot) and
`sangetsuki.tei.mentions.tsv`, and prints a case × category table.

### Categories

For a slot filled with entity E at predicate P:

| category | rule |
|---|---|
| `exophora` | E is `narrator` or `unspec_person` |
| `dep` | a mention of E is a dependency child of P, or P's parent (the head noun of a relative clause) |
| `intra` | otherwise, E is mentioned in the same sentence |
| `inter` | otherwise, E is mentioned in an earlier sentence |
| `cata` | E is mentioned only later |
| `nomention` | E is never mentioned overtly |

A group with members also counts as mentioned where all of its members are.
Dependencies are KWJA's; `override` corrects a category where the parse is
wrong. `dist_sent` is the distance in sentences to the nearest preceding overt
mention.

### TEI structure

- `<text>`: `<p>/<s>/<w>|<pc>`; mentions as `<rs ref="#entity" type subtype ana>`;
  quotations as `<said who toWhom direct>` (`rend="unmarked"` for speech without
  「」), with `@next`/`@prev` linking the fragments of a quotation that spans
  sentences.
- `<standOff>`: `<linkGrp type="pas">` with
  `<link type="ga|wo|ni|ga2" subtype="<category>" target="#<predicate head> #<mention or entity>">`
  (an overt argument points to its mention, a zero argument to the entity), and
  `<linkGrp type="bridging">` for ノ-arguments.
- `<teiHeader>`: entities in `<listPerson>` (groups as `<personGrp>`, with
  `<relation name="hasMember">`), all `@type`/`@subtype` values documented as
  `<classDecl>` taxonomies, narration as `<catRef>`.

## 5. Evaluation

### LLM predictions

`llm_predict.py` sends one request per predicate. The prompt contains the
synopsis, the entity list (label and note from the entities sheet), the context
and the target sentence with the predicate marked 【】; a JSON schema restricts
each answer to an entity id or `none`. Output is appended to a TSV and the run
is resumable; each request is logged to a `.jsonl` file next to it.

Context is either the preceding sentences (`--context 5`) or, with
`--fulltext`, the whole text with sentence numbers, which is placed in an
identical prefix of every request so that it is cached; in this mode one
sentence is added to the system prompt (本文全体が与えられています。対象文より後の部分も
手がかりにしてかまいません。) and the target sentence is given with its number.

```
# local model (Ollama)
uv run python llm_predict.py data/sangetsuki/sangetsuki.knp data/sangetsuki/sangetsuki.txt data/sangetsuki/sangetsuki_v02.xlsx \
    --model qwen3.5:9b --think off --num-ctx 16384 \
    --prompt prompts/prompt_a.txt --synopsis data/sangetsuki/synopsis.txt --cases ga,wo,ni \
    --fulltext -o runs/sangetsuki/sangetsuki_qwen_a_full.tsv

# commercial model (LiteLLM)
uv run python llm_predict.py ... --backend litellm --model anthropic/claude-sonnet-5-5 --reasoning-effort low \
    --prompt prompts/prompt_a.txt --synopsis ... --cases ga,wo,ni --fulltext --max-cost 3 \
    -o runs/sangetsuki/sangetsuki_sonnet55_a_full.tsv
```

`--limit N` runs only the first N predicates, to check the setup and the cost
estimate first. `--max-cost` stops a run when the estimated spend (LiteLLM's
price table) reaches the given amount in USD. Temperature 0 is sent to models
that accept it. `--exclude ID` leaves an entity out of the list.

### Scoring

```
uv run python evaluate.py data/sangetsuki/sangetsuki.knp data/sangetsuki/sangetsuki.txt data/sangetsuki/sangetsuki_v02.xlsx \
    --kwja --baseline --cases ga,wo,ni \
    --pred sonnet55_a_full=runs/sangetsuki/sangetsuki_sonnet55_a_full.tsv \
    --out runs/sangetsuki/sangetsuki_sonnet55_a_full.eval.tsv --wide runs/sangetsuki/sangetsuki_wide.tsv
```

- Scores are slot-level (predicate × case) on the predicates KWJA detected. A
  prediction is correct if it names the gold entity (or exactly the members of
  a gold group); a wrong character counts as a false positive and a miss, and
  filling a slot that is empty in the gold as a false positive.
- Output: precision, recall and F1 overall and by case, and recall by category,
  by narration vs. speech and by mention type.
- KWJA's predictions are mapped to entities through the gold mentions; its
  exophoric 著者 is mapped to the speaker inside a quotation and otherwise to
  `--author` (default `narrator`; for a character-narrator, that character's id).
- `--baseline`: the most frequent gold character in every ガ slot.
- `--out`: one row per slot and system, for error analysis.
- `--wide`: one row per slot, one column per system, sorted by how many systems
  got it wrong.

### Settings of the pilot study

| setting | values |
|---|---|
| models | Qwen3.5 9B (Ollama, `--think off`); GPT-5.4 mini (`openai/gpt-5.4-mini-2026-03-17`, reasoning `none` and `low`); Claude Sonnet 5.5 (`anthropic/claude-sonnet-5-5`, reasoning `low`) |
| prompts | `prompt_a.txt`, `prompt_b.txt` |
| context | `--context 5` or `--fulltext` |
| always | `--cases ga,wo,ni --synopsis <text synopsis>` |
| 『舞姫』 | `--exclude narrator` (llm_predict) and `--author <narrator's id>` (evaluate) |


## Texts, licence and citation

Source texts: 

Nakajima, Atsushi [中島敦]. Sangetsuki [山月記]. Aozora Bunko [青空文庫], 2 Nov. 2010, https://www.aozora.gr.jp/cards/000119/card624.html. Based on Riryō・Sangetsuki [李陵・山月記], Shinchōsha, 1969.

Mori, Ōgai [森鷗外]. Maihime [舞姫]. Aozora Bunko [青空文庫], 28 June 2026, https://www.aozora.gr.jp/cards/000129/card58126.html. Based on Maihime [舞姫], Shūeisha, 2011.

Code: [MIT]. 

Annotations and model outputs: CC BY-NC-SA 4.0.

Citation: Camilleri, G. (2026). litcoref: Characters and Zero Aarguments in Literary Japanese (Version v0.2) [Computer software]. Zenodo. https://doi.org/10.5281/zenodo.24683865.
