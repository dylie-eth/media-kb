"""`mkb` command line. Thin: parse flags, load config, call pipeline/search, print. No logic of its own."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from mkb import __version__
from mkb.core.config import Secrets, Settings, load_secrets, load_settings
from mkb.core.errors import MkbError
from mkb.core.models import (
    FrameObservations,
    ManifestRow,
    MetaFilter,
    SearchQuery,
    Synthesis,
    VideoRecord,
    VideoSummary,
)
from mkb.core.status import Status
from mkb.core.types import Kind, Order
from mkb.kb.validate import validate_bundle
from mkb.pipeline.fill import pending as fill_pending
from mkb.pipeline.fill import put as fill_put
from mkb.pipeline.fill import put_enrichment as fill_put_enrichment
from mkb.pipeline.fill import put_synthesis as fill_put_synthesis
from mkb.pipeline.fill import put_wiki as fill_put_wiki
from mkb.pipeline.registry import available
from mkb.pipeline.run import (
    Providers,
    RunOptions,
    rebuild_state,
    refresh_stats,
    render_all,
    requeue,
    run_kb,
    stale,
)
from mkb.runtime.progress import setup_logging
from mkb.search.catalog import query as sql_query
from mkb.state.store import StateStore

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
    help="Turn TikTok and other media collections into searchable markdown knowledgebases.",
)
state_app = typer.Typer(no_args_is_help=True, help="State database maintenance.")
schema_app = typer.Typer(no_args_is_help=True, help="JSON Schemas for the file formats.")
config_app = typer.Typer(no_args_is_help=True, help="Inspect configuration.")
fill_app = typer.Typer(
    no_args_is_help=True, help="External fill: visuals, then summaries; wiki and creator enrichment."
)
app.add_typer(state_app, name="state")
app.add_typer(schema_app, name="schema")
app.add_typer(config_app, name="config")
app.add_typer(fill_app, name="fill")
out = Console()
err = Console(stderr=True)


class Ctx:
    config: Path | None = None
    fake: bool = False


CTX = Ctx()
KbArg = Annotated[str, typer.Argument(help="Knowledgebase name from config [kbs.<name>].")]


def _load() -> tuple[Settings, Secrets]:
    return load_settings(CTX.config), load_secrets()


def _overrides() -> Mapping[tuple[Kind, str], str] | None:
    if not CTX.fake:
        return None
    from mkb.testing.fakes import FAKES

    return FAKES


@app.callback()
def main(
    config: Annotated[
        Path | None,
        typer.Option(
            "--config", "-c", help="Project mkb.toml. Default: $MKB_CONFIG, else the nearest in cwd or above."
        ),
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
    fake: Annotated[
        bool, typer.Option("--fake", hidden=True, help="Use fake network/model providers.")
    ] = False,
) -> None:
    CTX.config, CTX.fake = config, fake or os.environ.get("MKB_FAKE_PROVIDERS") == "1"
    try:
        secrets = load_secrets().values()
    except Exception:
        secrets = ()
    setup_logging(verbose, secrets)


def entry() -> None:
    """Console-script entry: typed errors become one red line and exit code 2, no traceback."""
    try:
        app()
    except MkbError as e:
        err.print(f"[red]{type(e).__name__}:[/red] {escape(str(e))}")
        sys.exit(2)


@app.command()
def version() -> None:
    """Print the mkb version."""
    out.print(__version__)


@app.command()
def init(kb: Annotated[str, typer.Argument()] = "my-kb") -> None:
    """Create mkb.toml (if missing), .env.example, and the kbs/state/tmp folders."""
    cfg = CTX.config or Path("mkb.toml")
    if not cfg.exists():
        cfg.write_text(INIT_TOML.format(kb=kb))
        out.print(f"wrote {cfg}; edit [kbs.{kb}] sources, then `mkb doctor`")
    else:
        out.print(f"{cfg} exists; left unchanged")
    env_example = cfg.parent / ".env.example"
    if not env_example.exists():
        env_example.write_text("# copy to .env; never commit .env\nMKB_OPENROUTER_API_KEY=\n")
    settings, _ = _load()
    for d in (settings.project.kbs_dir, settings.project.state_dir, settings.project.tmp_dir):
        d.mkdir(parents=True, exist_ok=True)


@app.command()
def doctor() -> None:
    """Check binaries, extras, keys, cookies and config. Never changes anything."""
    t = Table("check", "ok", "detail")
    ok_all = True
    try:
        settings, secrets = _load()
        t.add_row("config", "yes", f"{settings.layers()} ({len(settings.kbs)} KBs)")
        optional = {"mlx_audio", "mlx_vlm", "faster_whisper"}
        if settings.stt.resolved() == "faster-whisper":
            optional -= {"faster_whisper"}
        if settings.stt.resolved() == "mlx":
            optional -= {"mlx_audio"}
        if settings.llm.vision == "local":
            optional -= {"mlx_vlm"}
        for st in available(settings, secrets):
            t.add_row(st.name, "yes" if st.ok else "[red]no[/red]", st.detail)
            ok_all &= st.ok or st.name in optional
    except MkbError as e:
        t.add_row("config", "[red]no[/red]", str(e))
        ok_all = False
    out.print(t)
    raise typer.Exit(0 if ok_all else 1)


def _print_report(r: Any) -> None:
    counts = ", ".join(f"{k} {v}" for k, v in sorted(r.counts.items()))
    out.print(
        f"[bold]{r.kb}[/bold] {r.command}: {r.discovered} discovered; {counts}; "
        f"{r.changed_files} files changed; ${r.cost_usd:.2f}; {r.duration_s:.0f}s"
    )
    if r.breaker_tripped:
        out.print(
            "[red]stopped: TikTok rate-limited or blocked repeatedly.[/red] Wait >= 30 min, refresh "
            "cookies, or check the IP; then rerun (it resumes)."
        )
    if r.budget_exceeded:
        out.print("[yellow]stopped: llm.max_usd_per_run reached.[/yellow]")
    if r.interrupted:
        out.print("[yellow]interrupted; rerun to resume.[/yellow]")


def _run(kb: str, opts: RunOptions) -> None:
    settings, secrets = _load()
    _print_report(run_kb(kb, settings, secrets, opts, overrides=_overrides()))


@app.command()
def collect(
    kb: KbArg, source: Annotated[str | None, typer.Option(help="Only this source id.")] = None
) -> None:
    """Discover videos from the KB's sources (metadata only, no downloads)."""
    _run(kb, RunOptions(process=False, wiki=False, index=False, source=source, command="collect"))


@app.command()
def process(
    kb: KbArg,
    limit: Annotated[int | None, typer.Option(help="Max videos this run.")] = None,
    index: Annotated[bool, typer.Option(help="Update the qmd index afterwards.")] = True,
) -> None:
    """Download, transcribe, look at, and summarize pending videos; write notes."""
    _run(kb, RunOptions(collect=False, limit=limit, index=index, command="process"))


@app.command()
def run(
    kb: KbArg,
    limit: Annotated[int | None, typer.Option(help="Max videos this run.")] = None,
    index: Annotated[bool, typer.Option(help="Update the qmd index.")] = True,
    embed: Annotated[bool, typer.Option(help="Compute qmd embeddings (slow first time).")] = True,
    wiki_llm: Annotated[bool, typer.Option(help="LLM synthesis on topic pages.")] = True,
    order: Annotated[
        Order,
        typer.Option(help="Which pending videos first: oldest (discovery order) or newest (posted date)."),
    ] = Order.OLDEST,
) -> None:
    """collect + process + wiki + index: the everyday command. Safe to rerun; resumes."""
    _run(kb, RunOptions(limit=limit, index=index, embed=embed, wiki_llm=wiki_llm, order=order))


@app.command()
def status(kb: Annotated[str | None, typer.Argument()] = None) -> None:
    """Counts per status, last run, and recent errors."""
    settings, _ = _load()
    if kb:
        settings.kb(kb)  # unknown KB: say which config was loaded, not "empty"
    store = StateStore(settings.project.state_dir / "mkb.db")
    try:
        for name in [kb] if kb else sorted(settings.kbs):
            counts = store.counts(name)
            out.print(
                f"[bold]{name}[/bold]: "
                + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "empty")
            )
            if (last := store.last_run(name)) is not None:
                when = last.finished_at.astimezone()
                out.print(f"  last run {last.run_id} ({last.command}) finished {when:%Y-%m-%d %H:%M %Z}")
            for e in store.last_errors(name, 5):
                out.print(f"  [red]{e['error_class']}[/red] {e['key']}: {str(e['last_error'])[:120]}")
    finally:
        store.close()


@app.command()
def retry(
    kb: KbArg,
    dead: Annotated[bool, typer.Option(help="Also requeue dead items.")] = False,
    gaps: Annotated[bool, typer.Option(help="Requeue done items that have gaps (e.g. no summary).")] = False,
    key: Annotated[list[str] | None, typer.Option(help="Only these keys (tiktok:<id>).")] = None,
) -> None:
    """Move retry (and optionally dead / gapped) items back to pending."""
    settings, _ = _load()
    statuses = [Status.RETRY] + ([Status.DEAD] if dead else []) + ([Status.DONE] if gaps else [])
    n = requeue(kb, settings, statuses=statuses, gaps_only=gaps and not dead, keys=key)
    out.print(f"{n} items requeued; run `mkb process {kb}`")


@app.command()
def reprocess(
    kb: KbArg,
    limit: Annotated[int | None, typer.Option()] = None,
    index: Annotated[bool, typer.Option(help="Update the qmd index afterwards.")] = True,
    force: Annotated[
        bool,
        typer.Option(help="Re-run transcription and summary from kept media, even when fingerprints match."),
    ] = False,
) -> None:
    """Requeue every done item and process again. Stages whose fingerprints still match are reused
    (no download, no model call); only stale stages re-run. Pass --force to re-extract from
    kept local media. See `mkb stale` first."""
    settings, _ = _load()
    n = requeue(kb, settings, statuses=[Status.DONE])
    out.print(f"{n} items requeued")
    _run(kb, RunOptions(collect=False, limit=limit, index=index, command="reprocess", force=force))


@app.command()
def render(kb: KbArg) -> None:
    """Re-render every note from its sidecar (after a template change). No network, no models."""
    settings, _ = _load()
    out.print(f"{render_all(kb, settings)} files changed")


@app.command()
def wiki(
    kb: KbArg, llm: Annotated[bool, typer.Option(help="LLM synthesis for changed topics.")] = True
) -> None:
    """Recompile wiki pages, indexes and manifest from the notes."""
    _run(kb, RunOptions(collect=False, process=False, wiki_llm=llm, index=False, command="wiki"))


@app.command()
def index(kb: KbArg, embed: Annotated[bool, typer.Option(help="Compute embeddings.")] = True) -> None:
    """Sync the KB into the local qmd index (.qmd/)."""
    settings, secrets = _load()
    rep = (
        Providers(settings, secrets)
        .search()
        .sync(kb, settings.kb_dir(kb), settings.kb(kb).description, embed=embed)
    )
    out.print(f"indexed {rep.files} files in {rep.duration_s:.1f}s (embedded: {rep.embedded})")


def _filters(
    creator: str | None, topic: str | None, hashtag: str | None, tags: list[str], after: str | None
) -> list[MetaFilter]:
    f: list[MetaFilter] = []
    if creator:
        f.append(
            MetaFilter(
                field="creator", operator="eq", value=creator if creator.startswith("@") else f"@{creator}"
            )
        )
    if topic:
        f.append(MetaFilter(field="topics", operator="in", value=topic))
    if hashtag:
        f.append(MetaFilter(field="hashtags", operator="in", value=hashtag.lstrip("#")))
    f += [MetaFilter(field="tags", operator="in", value=t) for t in tags]
    if after:
        d = date.fromisoformat(after if len(after) > 7 else f"{after}-01")
        f.append(MetaFilter(field="posted_ym", operator="gte", value=d.year * 100 + d.month))
    return f


@app.command()
def search(
    text: Annotated[str, typer.Argument()],
    kb: Annotated[str | None, typer.Option(help="Limit to one KB.")] = None,
    mode: Annotated[Literal["hybrid", "bm25", "vector"], typer.Option()] = "hybrid",
    n: Annotated[int, typer.Option("-n")] = 10,
    creator: Annotated[str | None, typer.Option()] = None,
    topic: Annotated[str | None, typer.Option()] = None,
    hashtag: Annotated[str | None, typer.Option()] = None,
    tag: Annotated[list[str] | None, typer.Option(help="Curated tag; repeat to require several.")] = None,
    after: Annotated[str | None, typer.Option(help="YYYY-MM: posted in or after this month.")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Search notes and wiki pages (qmd hybrid by default)."""
    settings, secrets = _load()
    q = SearchQuery(
        text=text,
        kb=kb,
        mode=mode,
        limit=n,
        filters=tuple(_filters(creator, topic, hashtag, tag or [], after)),
    )
    hits = Providers(settings, secrets).search().search(q)
    if as_json:
        out.print_json(json.dumps([h.model_dump() for h in hits]))
        return
    for h in hits:
        out.print(f"[bold]{h.score:.2f}[/bold] {h.kb}/{h.path}  {escape(h.title)}")
        if h.snippet:
            out.print("    " + h.snippet.strip()[:200], markup=False)


@app.command()
def get(ref: Annotated[str, typer.Argument(help="qmd://kb/path or #docid")]) -> None:
    """Print one document from the index."""
    settings, secrets = _load()
    out.print(Providers(settings, secrets).search().get(ref).text, markup=False)


@app.command()
def ask(
    question: Annotated[str, typer.Argument()],
    kb: Annotated[str | None, typer.Option()] = None,
    n: Annotated[int, typer.Option("-n", help="Documents to include.")] = 5,
) -> None:
    """Print a retrieval pack (top documents in full) for an agent to answer from, with citations."""
    settings, secrets = _load()
    idx = Providers(settings, secrets).search()
    hits = idx.search(SearchQuery(text=question, kb=kb, limit=n))
    out.print(f"# Question\n\n{question}\n\n# Sources ({len(hits)})\n", markup=False)
    for h in hits:
        doc = idx.get(f"qmd://{h.kb}/{h.path}")
        out.print(
            f"\n---\n## {h.title} (kbs/{h.kb}/{h.path}, score {h.score:.2f})\n\n{doc.text}", markup=False
        )


@app.command()
def sql(
    query: Annotated[
        str, typer.Argument(help="SQL over tables videos, hashtags, topics, tags, sources, entities, claims.")
    ],
    kb: Annotated[list[str] | None, typer.Option(help="KBs to load (default: all).")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Read-only SQL over manifest.jsonl and summary entities and claims (in-memory SQLite)."""
    settings, _ = _load()
    names = kb or sorted(settings.kbs)
    cols, rows = sql_query({n: settings.kb_dir(n) for n in names}, query)
    if as_json:
        out.print_json(json.dumps([dict(zip(cols, r, strict=True)) for r in rows], default=str))
        return
    t = Table(*cols)
    for r in rows:
        t.add_row(*("" if v is None else str(v) for v in r))
    out.print(t)


@fill_app.command("pending")
def fill_pending_cmd(
    kb: Annotated[str, typer.Option("--kb", help="Knowledgebase name from config [kbs.<name>].")],
    stage: Annotated[
        Literal["visual", "summary", "wiki"], typer.Option("--stage", help="visual, summary, wiki.")
    ],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List notes with a visual or summary gap, with prompts and the matching schema."""
    settings, _ = _load()
    payload = fill_pending(kb, settings, stage)
    if as_json:
        out.print_json(data=payload)
        return
    items = payload["items"]
    out.print(f"{len(items)} pending {stage} in {kb}")
    for it in items:
        if stage == "wiki":
            out.print(f"  {it['slug']}  {it['note_path']}  {len(it['member_ids'])} videos")
            continue
        extra = f"  {len(it['frames'])} frames" if stage == "visual" else ""
        out.print(f"  {it['video_id']}  {it['note_path']}{extra}")


@fill_app.command("put")
def fill_put_cmd(
    kb: Annotated[str, typer.Option("--kb", help="Knowledgebase name from config [kbs.<name>].")],
    stage: Annotated[
        Literal["visual", "summary", "wiki", "enrichment", "synthesis"],
        typer.Option("--stage", help="visual, summary, wiki, enrichment, synthesis."),
    ],
    target: Annotated[
        str,
        typer.Argument(
            help="Video id; topic slug for wiki; creator slug for enrichment; page slug for synthesis."
        ),
    ],
    src: Annotated[
        Path,
        typer.Argument(help="JSON file matching the stage schema; markdown for enrichment and synthesis."),
    ],
) -> None:
    """Validate and write through the same renderer as the LLM path. Waits for state/mkb.lock (up to
    project.lock_timeout_s), so it is safe during a run."""
    settings, secrets = _load()
    text = src.read_text()
    match stage:
        case "wiki":
            out.print(f"wrote {fill_put_wiki(kb, settings, secrets, target, text)}")
        case "enrichment":
            out.print(f"wrote {fill_put_enrichment(kb, settings, secrets, target, text)}")
        case "synthesis":
            out.print(f"wrote {fill_put_synthesis(kb, settings, target, text)}")
        case "visual" | "summary":
            out.print(f"wrote {fill_put(kb, settings, secrets, stage, target, text).note_relpath()}")


@app.command()
def validate(kb: KbArg) -> None:
    """Check the bundle: OKF frontmatter, links, citations, qmd metadata, sidecars, manifest."""
    settings, _ = _load()
    problems = validate_bundle(settings.kb_dir(kb))
    for p in problems:
        out.print(f"[red]x[/red] {p}", markup=True)
    out.print(f"{len(problems)} problems")
    raise typer.Exit(1 if problems else 0)


@app.command("refresh-stats")
def refresh_stats_cmd(kb: KbArg) -> None:
    """Re-list sources (metadata only) and update view/like counts in existing notes."""
    settings, secrets = _load()
    out.print(f"{refresh_stats(kb, settings, secrets, overrides=_overrides())} files changed")


@app.command("stale")
def stale_cmd(kb: KbArg) -> None:
    """Show notes whose stage fingerprints differ from the current config (would re-run)."""
    settings, secrets = _load()
    for stage, keys in stale(kb, settings, secrets, overrides=_overrides()).items():
        out.print(f"{stage}: {len(keys)}")


@state_app.command("rebuild")
def state_rebuild(kb: KbArg) -> None:
    """Rebuild state rows from committed sidecars (fresh clone / new machine)."""
    settings, _ = _load()
    out.print(f"{rebuild_state(kb, settings)} items restored")


SCHEMAS: dict[str, Any] = {
    "video-record": VideoRecord,
    "manifest-row": ManifestRow,
    "video-summary": VideoSummary,
    "frame-observations": FrameObservations,
    "wiki-synthesis": Synthesis,
    "config": Settings,
}


@schema_app.command("export")
def schema_export(out_dir: Annotated[Path, typer.Option("--out")] = Path("schemas")) -> None:
    """Write JSON Schemas (CI fails if they drift from the committed copies)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, model in SCHEMAS.items():
        (out_dir / f"{name}.schema.json").write_text(
            json.dumps(model.model_json_schema(), indent=2, sort_keys=True) + "\n"
        )
    out.print(f"wrote {len(SCHEMAS)} schemas to {out_dir}/")


@config_app.command("show")
def config_show() -> None:
    """Print the effective config (TOML + env), secrets masked."""
    settings, secrets = _load()
    out.print_json(settings.model_dump_json())
    out.print(f"openrouter key: {'set' if secrets.openrouter_api_key else 'not set'}")


@app.command()
def mcp() -> None:
    """Serve search/get/sql over MCP (stdio). Needs the `mcp` extra."""
    from mkb.mcp import serve

    serve(CTX.config)


INIT_TOML = """\
# mkb.toml: project config for this directory. See README Config for locations and precedence.
# Machine overrides go in gitignored mkb.local.toml. Secrets go in .env, never here.

[privacy]
local_only = false

[stt]
# backend = "auto"          # mlx on macOS, faster-whisper on Linux
# model   = "small"

[llm]
vision    = "local"         # "local" | "openrouter" | "external" (runner fill)
summary   = "openrouter"
wiki      = "openrouter"       # "local" | "openrouter" | "external" (runner fill)
# summarize = false         # true: call the summary LLM during process

[kbs.{kb}]
title = "My KB"
description = "What this knowledgebase is about (used by search as context)."

  [[kbs.{kb}.sources]]
  id   = "favorites"
  kind = "collection"
  url  = "https://www.tiktok.com/@you/collection/Name-7300000000000000000"
"""
