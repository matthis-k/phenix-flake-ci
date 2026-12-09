"""Generate workspace dependency evidence, not architecture verdicts."""
import argparse
from collections import Counter, defaultdict
from html import escape
import json
from pathlib import Path
import subprocess
import sys


SCHEMA = 1


def run(args, cwd):
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=True).stdout


def snapshot(manifest, cargo, resolved, target):
    manifest = manifest.resolve(strict=True)
    command = [cargo, "metadata", "--format-version", "1", "--locked", "--offline",
               "--manifest-path", str(manifest)]
    if not resolved:
        command.append("--no-deps")
    if target:
        command += ["--filter-platform", target]
    metadata = json.loads(run(command, manifest.parent))
    root = Path(metadata["workspace_root"])
    workspace_ids = set(metadata["workspace_members"])
    members = {p["id"]: p for p in metadata["packages"]
               if p["id"] in workspace_ids}
    ids = {key: Path(p["manifest_path"]).relative_to(root).as_posix()
           for key, p in members.items()}
    node_rows = [{"id": ids[key], "name": p["name"],
                  "targets": sorted({kind for x in p["targets"] for kind in x["kind"]})}
                 for key, p in members.items()]
    edges = []

    def add(src, dst, name, kind, condition, **properties):
        edges.append({"from": ids[src], "to": ids[dst], "name": name,
                      "kind": kind or "normal", "condition": condition, **properties})

    if resolved:
        for node in metadata["resolve"]["nodes"]:
            if node["id"] not in members:
                continue
            for dep in node["deps"]:
                if dep["pkg"] in members:
                    for k in dep["dep_kinds"]:
                        add(node["id"], dep["pkg"], dep["name"], k["kind"], k["target"])
    else:
        member_by_dir = {Path(p["manifest_path"]).parent: key for key, p in members.items()}
        for key, p in members.items():
            for dep in p["dependencies"]:
                if not dep.get("path"):
                    continue
                dst = member_by_dir.get(Path(dep["path"]))
                if dst is not None:
                    add(key, dst, dep["rename"] or dep["name"], dep["kind"], dep["target"],
                        optional=dep["optional"], defaultFeatures=dep["uses_default_features"],
                        features=sorted(dep["features"]))
    return {"schemaVersion": SCHEMA, "source": "cargo metadata", "scope": "workspace members only",
            "selection": {"mode": "resolved" if resolved else "declared-path", "target": target},
            "nodes": sorted(node_rows, key=lambda x: x["id"]), "edges": sorted(edges, key=stable)}


def stable(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def delta(base, head):
    if base["schemaVersion"] != SCHEMA or head["schemaVersion"] != SCHEMA:
        raise ValueError("unsupported evidence schema version")
    for field in ("schemaVersion", "source", "scope", "selection"):
        if base[field] != head[field]:
            raise ValueError(f"cannot compare snapshots with different {field}")
    out = {k: head[k] for k in ("schemaVersion", "source", "scope", "selection")}
    for label in ("nodes", "edges"):
        a = {stable(x): x for x in base[label]}
        b = {stable(x): x for x in head[label]}
        out[label] = {"added": [b[k] for k in sorted(b.keys() - a.keys())],
                      "removed": [a[k] for k in sorted(a.keys() - b.keys())]}
    return out


def line(edge):
    details = [edge["kind"], edge["name"]]
    if edge["condition"]:
        details.append(edge["condition"])
    if edge.get("optional"):
        details.append("optional")
    if edge.get("defaultFeatures") is False:
        details.append("without default features")
    if edge.get("features"):
        details.append("features: " + ", ".join(edge["features"]))
    return f'{edge["from"]} → {edge["to"]} (' + "; ".join(details) + ")"


def report(data):
    mode = data["selection"]["mode"]
    target = data["selection"]["target"] or "not filtered"
    lines = ["# Workspace architecture evidence", "",
             f"Source: Cargo metadata · {mode} · target: {target}", "",
             "Workspace edges only. Counts are leads, not policy. No runtime, module-level, or "
             "authority boundaries are inferred."]
    if isinstance(data["edges"], dict):
        for key in ("added", "removed"):
            lines += ["", f"## {key.title()}", ""]
            rows = [f'- Node: `{x["id"]}`' for x in data["nodes"][key]]
            rows += [f"- Edge: `{line(x)}`" for x in data["edges"][key]]
            lines += rows or ["None."]
        return "\n".join(lines) + "\n"

    nodes, edges = data["nodes"], data["edges"]
    pairs = {(e["from"], e["to"]) for e in edges if e["kind"] == "normal"}
    counts = Counter(dst for _, dst in pairs)
    lines += ["", f"{len(nodes)} crates, {len(edges)} typed edges.", "",
              "## Most depended-on crates (normal; distinct direct workspace consumers)", ""]
    lines += [f"- {n}: `{p}`" for p, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:10]]
    lines += ["", "## Edges", ""] + [f"- `{line(x)}`" for x in edges]
    return "\n".join(lines) + "\n"


def dot(data):
    # Quoted numeric node identifiers avoid Graphviz port/magic label handling.
    nodes = data["nodes"]
    keys = {x["id"]: f"n{i}" for i, x in enumerate(nodes)}
    groups = {}
    for e in data["edges"]:
        groups.setdefault((keys[e["from"]], keys[e["to"]]), set()).add(e["kind"])
    lines = ['digraph dependencies {', '  rankdir=LR;', '  node [shape=box];']
    lines += [f'  {keys[x["id"]]} [label={json.dumps(x["name"])}];' for x in nodes]
    for (a, b), kinds in sorted(groups.items()):
        styles = 'solid' if 'normal' in kinds else 'dashed'
        lines.append(f'  {a} -> {b} [style={styles}, tooltip={json.dumps(", ".join(sorted(kinds)))}];')
    return "\n".join(lines + ["}"]) + "\n"


def html_report(head, base=None):
    """Project a capture into a portable review view without inferring policy."""
    change = delta(base, head) if base is not None else None
    packages = {n["id"]: n["name"] for n in (base or head)["nodes"] + head["nodes"]}
    selectors = head["selection"]
    def badge(edge):
        return f'<span class="badge">{escape(edge["kind"])}</span>'
    def label(path):
        return f'<strong>{escape(packages[path])}</strong> <code>{escape(path)}</code>'
    def conditions(edge):
        values = [edge["condition"]] if edge["condition"] else []
        if edge.get("optional"):
            values.append("optional")
        if edge.get("defaultFeatures") is False:
            values.append("without default features")
        if edge.get("features"):
            values.append("features: " + ", ".join(edge["features"]))
        return escape("; ".join(values) or "—")
    def table(edges):
        if not edges:
            return "<p>None.</p>"
        rows = []
        for e in edges:
            rows.append(f'<tr><td>{label(e["from"])}</td><td>{label(e["to"])}</td>'
                        f'<td>{badge(e)}</td><td>{conditions(e)}</td></tr>')
        return ('<div class="table"><table><thead><tr><th>Consumer</th><th>Dependency</th>'
                '<th>Kind</th><th>Condition</th></tr></thead><tbody>'
                + "".join(rows) + "</tbody></table></div>")
    sections = []
    if change is not None:
        for action in ("added", "removed"):
            sections.append(f"<h2>{action.capitalize()} dependencies</h2>"
                            + table(change["edges"][action]))
            nodes = change["nodes"][action]
            if nodes:
                sections.append(f'<h3>{action.capitalize()} crate records</h3><ul>'
                                + "".join(f'<li>{label(n["id"])} ({escape(", ".join(n["targets"]))})</li>'
                                          for n in nodes) + '</ul>')
    kinds = Counter(e["kind"] for e in head["edges"])
    totals = " · ".join(f"{count} {kind}" for kind, count in sorted(kinds.items()))
    groups = {}
    outgoing, incoming = defaultdict(list), defaultdict(list)
    for edge in head["edges"]:
        outgoing[edge["from"]].append(edge)
        incoming[edge["to"]].append(edge)
    for node in head["nodes"]:
        path = node["id"]
        group = path.split("/")[0] if "/" in path else "workspace root"
        groups.setdefault(group, []).append(path)
    index = []
    for group, paths in sorted(groups.items()):
        index.append(f'<h3>{escape(group)} <small>{len(paths)} crates</small></h3>')
        for path in paths:
            out, inc = outgoing[path], incoming[path]
            index.append(f'<details><summary>{label(path)} '
                            f'<small>{len(out)} outgoing · {len(inc)} incoming</small></summary>'
                            '<h4>Outgoing</h4>' + table(out) + '<h4>Incoming</h4>' + table(inc) + '</details>')
    overview = f'{len(head["nodes"])} workspace crates · {len(head["edges"])} typed edges'
    return ("""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Workspace structural evidence</title><style>
:root{color-scheme:light dark;--border:#8792a766;--muted:#607189}
body{max-width:70rem;margin:2.4rem auto;padding:0 1rem;font:16px/1.5 system-ui,sans-serif}
h1,h2,h3,h4{line-height:1.2;margin-bottom:.6em}h2{margin-top:1.6em}
.lead,details,table{border:1px solid var(--border);border-radius:.5rem}
.lead,details{padding:.75rem 1rem}details{margin:.5rem 0}summary{cursor:pointer}
small{margin-left:.5rem}code{font-size:.82em;overflow-wrap:anywhere;display:block}
small,.badge{font-weight:600}.badge{border:1px solid var(--border);padding:.1em .45em;border-radius:.3em}
.table{overflow:auto}table{width:100%;border-spacing:0;text-align:left}
th,td{padding:.5rem .65rem;border-bottom:1px solid var(--border);vertical-align:top}
tr:last-child td{border-bottom:0}td:nth-child(3){white-space:nowrap}
</style><main><h1>Workspace structural evidence</h1>"""
            + f'<div class="lead"><strong>{overview}</strong><br>{escape(totals)}<br>'
            + f'Cargo metadata · {escape(selectors["mode"])} · target: {escape(selectors["target"] or "not filtered")}</div>'
              '<p>Consumer → dependency. Normal means a regular dependency declaration, not a proof of runtime use. '
              'Dev and build are separate. Workspace members only; no external crates, call graph, or policy verdict.</p>'
            + ('<p><a href="#crate-index">Skip to the crate index</a></p>' if change is not None else
               '<p>This report has no baseline.</p>')
            + "".join(sections)
            + '<h2 id="crate-index">Crate index</h2>'
            + "".join(index) + '</main></html>\n')


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="Extract a Cargo workspace")
    capture.add_argument("--manifest-path", type=Path, default=Path("Cargo.toml"))
    capture.add_argument("--cargo", default="cargo")
    capture.add_argument("--resolved", action="store_true")
    capture.add_argument("--target")
    capture.add_argument("--format", choices=("json", "markdown", "dot"), default="json")
    compare = commands.add_parser("compare", help="Compare captures from two revisions")
    compare.add_argument("base", type=Path)
    compare.add_argument("head", type=Path)
    compare.add_argument("--format", choices=("json", "markdown"), default="json")
    view = commands.add_parser("render", help="Render a saved capture without re-extracting")
    view.add_argument("snapshot", type=Path)
    view.add_argument("--format", choices=("markdown", "dot"), required=True)
    review = commands.add_parser("review", help="Render optional offline HTML review evidence")
    review.add_argument("head", type=Path)
    review.add_argument("--base", type=Path)
    opts = cli.parse_args(argv)
    if opts.command == "capture" and opts.target and not opts.resolved:
        cli.error("--target requires --resolved")
    try:
        if opts.command == "review":
            head = json.loads(opts.head.read_text(encoding="utf-8"))
            base = json.loads(opts.base.read_text(encoding="utf-8")) if opts.base else None
            if head["schemaVersion"] != SCHEMA or not isinstance(head["edges"], list):
                raise ValueError("expected a schema 1 capture")
            sys.stdout.write(html_report(head, base))
            return
        if opts.command == "capture":
            data = snapshot(opts.manifest_path, opts.cargo, opts.resolved, opts.target)
        elif opts.command == "render":
            data = json.loads(opts.snapshot.read_text())
            if data["schemaVersion"] != SCHEMA or not isinstance(data["edges"], list):
                raise ValueError("expected a schema 1 capture")
        else:
            data = delta(json.loads(opts.base.read_text()), json.loads(opts.head.read_text()))
        render = {"json": lambda d: json.dumps(d, indent=2, sort_keys=True) + "\n",
                  "markdown": report, "dot": dot}
        sys.stdout.write(render[opts.format](data))
    except subprocess.CalledProcessError as e:
        cli.exit(1, f"architecture evidence: cargo metadata failed: {e.stderr}")
    except (OSError, KeyError, TypeError, ValueError) as e:
        cli.exit(1, f"architecture evidence: {e}\n")


if __name__ == "__main__":
    main()
