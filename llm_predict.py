"""Ask an LLM (local through Ollama, or an API model through LiteLLM) to fill ガ / ヲ / ニ / ガ２ for every predicate KWJA found.

One request per predicate. The model sees the entity list from the workbook,
the previous sentences as context (or, with --fulltext, the whole text with
sentence numbers), and the target sentence with the predicate marked 【】 —
no gold annotation. Output is constrained by a JSON schema whose
only allowed values are the entity ids and "none", so every answer is scorable.

Results are appended to the output TSV as they arrive; if the run stops, start
it again with the same command and it skips what is done.

Usage:
    uv run python data/sangetsuki/sangetsuki.knp data/sangetsuki/sangetsuki.txt data/sangetsuki/sangetsuki_v02.xlsx \\
        --model qwen3.5:9b --think off --prompt prompts/prompt_a.txt. --fulltext -o runs/sangetsuki/sangetsuki_qwen_a_full.tsv
Then:
    uv run python evaluate.py ... --pred qwen_a=runs/sangetsuki/sangetsuki_qwen_a_full.tsv

--fulltext puts synopsis, entity list and the whole numbered text at the start
of every request, identical each time, and only the target sentence at the
end. Ollama keeps the computation for an identical prefix, so after the first
request only the end is processed. Templates use {context_block} for this
(prompt_a.txt, prompt_b.txt).

--backend litellm sends the same requests to an API model through LiteLLM e.g.
    --backend litellm --model openai/gpt-5.4-mini-2026-03-17 --reasoning-effort none --max-cost 3
    --backend litellm --model anthropic/claude-sonnet-5-5 --reasoning-effort low --max-cost 3
(use the reasoning-effort values the model's documentation lists)
Same prompts, same JSON schema, same output files. --max-cost stops the run
when the estimated spend (LiteLLM's price table) reaches that many dollars;
it can be resumed later. With --fulltext, the identical prefix is cached by
the provider (OpenAI automatically; Anthropic through a cache marker the
script adds), which makes the repeated full text much cheaper.
"""
from __future__ import annotations

import argparse
import csv
import json
import time
import urllib.request
from pathlib import Path

from openpyxl import load_workbook

from litcoref_common import build_corpus
from sheet2tei import Problems, read_entities

CASE_KEYS = ["ga", "wo", "ni", "ga2"]


def load_template(path: str) -> tuple[str, str]:
    text = Path(path).read_text(encoding="utf-8")
    if "### SYSTEM" not in text or "### USER" not in text:
        raise SystemExit(f"{path}: needs a '### SYSTEM' and a '### USER' section")
    system, user = text.split("### USER", 1)
    return system.replace("### SYSTEM", "", 1).strip(), user.strip()


def entity_block(ents, exclude: set[str]) -> tuple[str, list[str]]:
    lines, ids = [], []
    for e in ents.values():
        if e.kind == "place" or e.id in exclude:
            continue
        desc = e.label
        if e.members:
            desc += "（グループ：" + "、".join(ents[m].label for m in e.members if m in ents) + "）"
        if e.note:
            desc += f"（{e.note}）"
        lines.append(f"- {e.id}：{desc}")
        ids.append(e.id)
    return "\n".join(lines), ids


def schema(ids: list[str], explain: bool, cases: list[str]) -> dict:
    choice = {"type": "string", "enum": ids + ["none"]}
    props = {"reason": {"type": "string"}} if explain else {}
    props.update({k: choice for k in cases})
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def call_ollama(host: str, body: dict, timeout: int) -> dict:
    req = urllib.request.Request(f"{host}/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def context_for(corpus, sidx: int, n: int) -> str:
    out, para = [], None
    for s in corpus.sents[max(0, sidx - n):sidx]:
        if para is not None and s.para != para:
            out.append("\n")
        out.append(s.text())
        para = s.para
    return "".join(out) or "（なし）"


def ask_ollama(args, system, prefix, suffix, fmt) -> tuple[str, dict]:
    body = {"model": args.model, "stream": False, "format": fmt,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prefix + suffix}],
            "options": {"temperature": 0, "num_ctx": args.num_ctx}, "keep_alive": "30m"}
    if args.think:
        body["think"] = args.think == "on"
    if args.threads:
        body["options"]["num_thread"] = args.threads
    resp = call_ollama(args.host, body, args.timeout)
    stats = {k: resp.get(k) for k in ("prompt_eval_count", "prompt_eval_duration", "eval_duration")}
    if stats["prompt_eval_count"] is not None and stats["prompt_eval_count"] >= 0.98 * args.num_ctx:
        raise SystemExit(f"The prompt filled num_ctx ({stats['prompt_eval_count']} tokens); "
                         f"it was probably cut. Raise --num-ctx.")
    content = resp.get("message", {}).get("content", "")
    if not content:
        raise ValueError(f"empty answer, done_reason={resp.get('done_reason')}")
    stats["info"] = (f"prompt_eval {stats['prompt_eval_count']} tokens in "
                     f"{(stats['prompt_eval_duration'] or 0) / 1e9:.1f}s")
    return content, stats


def ask_litellm(args, system, prefix, suffix, fmt) -> tuple[str, dict]:
    import litellm
    litellm.drop_params = True          # e.g. reasoning models that only accept the default temperature
    anthropic = args.model.startswith(("anthropic/", "claude"))
    cache = {"cache_control": {"type": "ephemeral"}} if anthropic else {}
    # cache marker on the part that is identical in every request
    sys_block = {"type": "text", "text": system, **(cache if not args.fulltext else {})}
    user = [{"type": "text", "text": prefix, **(cache if args.fulltext else {})}, {"type": "text", "text": suffix}]
    kw = {}
    if args.temperature != "none":
        kw["temperature"] = float(args.temperature)
    if args.reasoning_effort:
        kw["reasoning_effort"] = args.reasoning_effort
    if args.api_base:
        kw["api_base"] = args.api_base
    resp = litellm.completion(
        model=args.model, timeout=args.timeout, num_retries=6,
        messages=[{"role": "system", "content": [sys_block]}, {"role": "user", "content": user}],
        response_format={"type": "json_schema",
                         "json_schema": {"name": "arguments", "schema": fmt, "strict": True}},
        **kw)
    usage = resp.get("usage") or {}
    details = getattr(usage, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", None) if details else None
    try:
        cost = litellm.completion_cost(completion_response=resp)
    except Exception:
        cost = None
    stats = {"prompt_tokens": getattr(usage, "prompt_tokens", None), "cached_tokens": cached,
             "completion_tokens": getattr(usage, "completion_tokens", None), "cost": cost}
    stats["info"] = (f"{stats['prompt_tokens']} prompt tokens ({cached or 0} cached), "
                     f"{stats['completion_tokens']} output tokens, "
                     + (f"${cost:.4f}" if cost is not None else "cost unknown"))
    msg = resp.choices[0].message
    reasoning = getattr(msg, "reasoning_content", None)
    if reasoning:
        stats["reasoning"] = reasoning          # kept in the .jsonl log, for error analysis
    return msg.content or "", stats


def context_block(corpus, sidx: int, n: int, fulltext_block: str) -> str:
    if fulltext_block:
        return fulltext_block
    return "## 文脈（前の文）\n" + context_for(corpus, sidx, n)


def numbered_text(corpus) -> str:
    """The whole text, one sentence per line with its id, a blank line between paragraphs."""
    out, para = [], None
    for s in corpus.sents:
        if para is not None and s.para != para:
            out.append("")
        out.append(f"[{s.sid}] {s.text()}")
        para = s.para
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("knp"); ap.add_argument("text"); ap.add_argument("sheet")
    ap.add_argument("--model", required=True,
                    help="Ollama model (qwen3.5:9b) or, with --backend litellm, provider/model (openai/gpt-5.4-mini-2026-03-17)")
    ap.add_argument("--backend", choices=["ollama", "litellm"], default="ollama")
    ap.add_argument("--max-cost", type=float, help="litellm: stop when the estimated spend reaches this (USD)")
    ap.add_argument("--reasoning-effort", help="litellm: e.g. none / low for reasoning models")
    ap.add_argument("--api-base", help="litellm: custom endpoint")
    ap.add_argument("--temperature", default="0",
                    help="litellm: temperature (default 0); 'none' to send none, for models that reject it")
    ap.add_argument("--prompt", required=True, help="prompt template file")
    ap.add_argument("-o", "--out", required=True, help="predictions TSV (appended to, resumable)")
    ap.add_argument("--context", type=int, default=5, help="number of preceding sentences (default 5)")
    ap.add_argument("--exclude", action="append", default=[], help="entity id to leave out of the list")
    ap.add_argument("--explain", action="store_true", help="ask for a one-sentence reason before the answer")
    ap.add_argument("--think", choices=["on", "off"], help="thinking mode for models that have it (off for Qwen3.5 in the pilot)")
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--host", default="http://localhost:11434")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--limit", type=int, help="only the first N predicates")
    ap.add_argument("--cases", default="ga,wo,ni,ga2", help="slots to ask for (default ga,wo,ni,ga2)")
    ap.add_argument("--synopsis", help="text file with title, author and a short synopsis for the model")
    ap.add_argument("--threads", type=int, help="CPU threads for Ollama (leave some free for other work)")
    ap.add_argument("--fulltext", action="store_true",
                    help="give the whole text (cached prefix) instead of the previous --context sentences")
    args = ap.parse_args()

    corpus = build_corpus(args.knp, args.text)
    P = Problems()
    ents = read_entities(load_workbook(args.sheet, data_only=True), P)
    if P.errors:
        raise SystemExit("\n".join(P.errors))
    block, ids = entity_block(ents, set(args.exclude))
    system, user_tpl = load_template(args.prompt)
    cases = [c.strip() for c in args.cases.split(",") if c.strip() in CASE_KEYS]
    fmt = schema(ids, args.explain, cases)
    synopsis = Path(args.synopsis).read_text(encoding="utf-8").strip() if args.synopsis else ""
    if args.explain:
        system += "\n\n回答の前に、reason に根拠を一文で書いてください。"
    fulltext_block = ""
    if args.fulltext:
        if "{context_block}" not in user_tpl:
            raise SystemExit(f"{args.prompt}: --fulltext needs a template with {{context_block}} (e.g. prompt_a.txt)")
        fulltext_block = "## 本文（全文。[s1] などは文番号）\n" + numbered_text(corpus)
        system += "\n\n本文全体が与えられています。対象文より後の部分も手がかりにしてかまいません。"
        n_chars = len(system) + len(synopsis) + len(block) + len(fulltext_block)
        print(f"Full text: {len(corpus.sents)} sentences; prompt about {n_chars} characters "
              f"(num_ctx {args.num_ctx})")
        if args.backend == "ollama" and n_chars > 0.8 * args.num_ctx:
            raise SystemExit(f"The prompt may not fit in num_ctx {args.num_ctx}: Ollama would silently cut "
                             f"its beginning. Use --num-ctx {1 << (int(n_chars * 1.3)).bit_length()}")

    out = Path(args.out)
    done = set()
    if out.exists():
        with out.open(encoding="utf-8") as f:
            done = {r["pid"] for r in csv.DictReader(f, delimiter="\t")}
    new_file = not out.exists()
    log = out.with_suffix(".jsonl").open("a", encoding="utf-8")
    remaining = [p for p in corpus.preds if p.pid not in done]
    preds = remaining[: args.limit]
    print(f"{len(corpus.preds)} predicates, {len(done)} already done, {len(preds)} to go; "
          f"{len(ids)} entities in the list")

    with out.open("a", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        if new_file:
            w.writerow(["pid", "case", "entity", "model", "prompt"])
        t0 = time.time()
        ask = ask_litellm if args.backend == "litellm" else ask_ollama
        if args.backend == "litellm" and args.max_cost is not None:
            import litellm
            try:
                priced = bool(litellm.get_model_info(args.model).get("input_cost_per_token"))
            except Exception:
                priced = False
            if not priced:
                raise SystemExit(f"LiteLLM has no price for {args.model}, so --max-cost cannot work. Update "
                                 "LiteLLM (uv lock --upgrade-package litellm, then uv sync) or drop --max-cost.")
        spent = 0.0
        for i, p in enumerate(preds, start=1):
            if args.max_cost is not None and spent >= args.max_cost:
                print(f"Stopped: estimated spend ${spent:.2f} reached --max-cost. Run again to continue.")
                break
            sentence = corpus.marked_sentence(p.sidx, p.bp)
            if args.fulltext:
                sentence = f"[{corpus.sents[p.sidx].sid}] {sentence}"
            # prefix: everything before the target sentence (identical across requests with --fulltext)
            before, after = user_tpl.split("{sentence}", 1)
            fill = lambda t: (t.replace("{entities}", block)
                               .replace("{context_block}", context_block(corpus, p.sidx, args.context, fulltext_block))
                               .replace("{context}", context_for(corpus, p.sidx, args.context)))
            prefix = (f"## 作品について\n{synopsis}\n\n" if synopsis else "") + fill(before)
            suffix = sentence + fill(after)
            content = ""
            try:
                content, stats = ask(args, system, prefix, suffix, fmt)
                answer = json.loads(content)
            except SystemExit:
                raise
            except Exception as e:     # keep going; the predicate is retried on the next run
                print(f"  {p.pid}: failed ({str(e)[:200]}); content={content[:80]!r}; will retry next run")
                continue
            bad = {k: v for k, v in answer.items() if k in cases and v not in ids and v != "none"}
            if bad:
                print(f"  {p.pid}: answer outside the entity list {bad}; written as given")
            spent += stats.get("cost") or 0
            if i <= 3:
                print(f"  {p.pid}: {stats.pop('info')}")
            stats.pop("info", None)
            user = prefix + suffix
            for k in cases:
                w.writerow([p.pid, k, answer.get(k, "none"), args.model, Path(args.prompt).name])
            f.flush()
            log.write(json.dumps({"pid": p.pid, "user": user if i == 1 or not args.fulltext else user[-400:],
                                 "answer": answer, **stats}, ensure_ascii=False) + "\n")
            if i % 10 == 0 or i == len(preds):
                rate = (time.time() - t0) / i
                print(f"  {i}/{len(preds)}  {rate:.1f}s per predicate, ~{rate * (len(preds) - i) / 60:.0f} min left"
                      + (f"; ${spent:.3f} so far, ~${spent / i * len(remaining):.2f} for all {len(remaining)} remaining" if spent else ""))
    log.close()
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
