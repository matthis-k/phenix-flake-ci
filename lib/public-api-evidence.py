"""Experimental, narrow Rust public API relationship projection."""
import argparse
import json
from pathlib import Path, PurePosixPath
import sys


def stable(value):
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def span_of(item):
    span = item.get("span")
    if not span:
        return None
    path = PurePosixPath(span["filename"])
    if path.is_absolute() or ".." in path.parts:
        return None
    return {"path": path.as_posix(), "line": span["begin"][0]}


def type_references(value):
    # This is a relationship projection, not a reconstruction of type syntax.
    # Include primitives so a public flag doesn't look untyped to the reviewer.
    if isinstance(value, dict):
        if "resolved_path" in value:
            yield ("path", str(value["resolved_path"]["id"]))
        if isinstance(value.get("primitive"), str):
            yield ("primitive", value["primitive"])
        for x in value.values():
            yield from type_references(x)
    elif isinstance(value, list):
        for x in value:
            yield from type_references(x)


def field_shape(ty, paths):
    """Render common types, never guess at an unsupported Rustdoc form."""
    if "primitive" in ty:
        return ty["primitive"]
    if "generic" in ty:
        return ty["generic"]
    if "resolved_path" in ty:
        path = ty["resolved_path"]
        summary = paths.get(str(path["id"]))
        if summary is None:
            return None
        name = "::".join(summary["path"])
        args = path.get("args")
        if args is None:
            return name
        angle = args.get("angle_bracketed")
        if angle is None or angle.get("constraints"):
            return None
        values = [field_shape(x["type"], paths) if "type" in x else x.get("lifetime")
                  for x in angle["args"]]
        return f"{name}<{', '.join(values)}>" if all(v is not None for v in values) else None
    if "borrowed_ref" in ty:
        ref = ty["borrowed_ref"]
        inner = field_shape(ref["type"], paths)
        if inner is None:
            return None
        lifetime = f"{ref['lifetime']} " if ref.get("lifetime") else ""
        mutable = "mut " if ref.get("is_mutable") else ""
        return f"&{lifetime}{mutable}{inner}"
    if "tuple" in ty:
        fields = [field_shape(t, paths) for t in ty["tuple"]]
        if all(x is not None for x in fields):
            return "(" + ", ".join(fields) + ("," if len(fields) == 1 else "") + ")"
    if "slice" in ty:
        inner = field_shape(ty["slice"], paths)
        return f"[{inner}]" if inner is not None else None
    if "array" in ty:
        info = ty["array"]
        inner = field_shape(info["type"], paths)
        return f"[{inner}; {info['len']}]" if inner is not None else None
    return None


def namespace(kind):
    if kind in {"function", "constant", "static"}:
        return "value"
    return "macro" if kind in {"macro", "proc_macro"} else "type"


def module_exports(index, paths, module, stack):
    """Walk local public use statements; explicit names beat glob candidates."""
    if module in stack:
        return {}
    stack = stack | {module}
    explicit, globbed = {}, {}
    for value in index[module]["inner"]["module"]["items"]:
        ident = str(value)
        item = index.get(ident)
        if item is None or item["visibility"] != "public":
            continue
        kind = next(iter(item["inner"]))
        name = item["name"]
        if kind == "use":
            use = item["inner"]["use"]
            ident = str(use["id"])
            name = use["name"]
            target = index.get(ident)
            if use["is_glob"]:
                if target and "module" in target["inner"]:
                    for key, ids in module_exports(index, paths, ident, stack).items():
                        globbed.setdefault(key, set()).update(ids)
                continue
            kind = next(iter(target["inner"])) if target else paths.get(ident, {}).get("kind", "unknown")
        key = (namespace(kind), name)
        explicit.setdefault(key, set()).add(ident)
    return globbed | explicit


def public_members(index, paths, root_id, crate_id):
    pending, visited = [root_id], set()
    members = set()
    while pending:
        module = pending.pop()
        if module in visited:
            continue
        visited.add(module)
        for bindings in module_exports(index, paths, module, set()).values():
            # Ambiguous glob names need compiler-level name resolution.
            if len(bindings) != 1:
                continue
            ident, = bindings
            item, meta = index.get(ident), paths.get(ident)
            if item is None or item["crate_id"] != crate_id or item["visibility"] != "public":
                continue
            if "module" in item["inner"]:
                pending.append(ident)
            elif meta and meta["crate_id"] == crate_id and any(
                    kind in item["inner"] for kind in ("function", "struct", "trait", "enum")):
                members.add(ident)
    return sorted(members, key=lambda x: paths[x]["path"])


def function_positions(item):
    signature = item["inner"]["function"]["sig"]
    return [(f"argument {i + 1}", ty) for i, (_, ty) in enumerate(signature["inputs"])] + [
        ("return", signature["output"])]


def field_declarations(index, name, fields, tuple_fields, inherited=False):
    for slot, field_id in enumerate(fields):
        if field_id is None:
            continue
        field = index[str(field_id)]
        visibility = field["visibility"]
        if visibility != "public" and not (inherited and visibility == "default"):
            continue
        label = str(slot) if tuple_fields else field["name"]
        yield ("field", f"{name}::{label}", [("field type", field["inner"]["struct_field"])], field)


def inherent_functions(index, paths, owner, impl_ids, coverage):
    """Retain the complete supported impl target, not just its nominal type."""
    for impl_id in impl_ids:
        entry = index[str(impl_id)]
        impl = entry["inner"]["impl"]
        if impl["trait"] is not None or impl["is_synthetic"] or impl["blanket_impl"] is not None:
            continue
        target = impl["for"]
        if str(target.get("resolved_path", {}).get("id")) != owner:
            continue
        shape = field_shape(target, paths)
        for child_id in impl["items"]:
            child = index[str(child_id)]
            if child["visibility"] != "public" or "function" not in child["inner"]:
                continue
            if shape is None:
                coverage["unsupportedInherentTargets"] += 1
                continue
            # Brackets keep method identities separate from fields and variants.
            yield ("inherent function", f"<{shape}>::{child['name']}",
                   function_positions(child), child)


def declarations(index, paths, members, coverage):
    for ident in members:
        item, meta = index[ident], paths[ident]
        name = "::".join(meta["path"])
        inner = item["inner"]
        if "function" in inner:
            yield ("function", name, function_positions(item), item)
        elif "trait" in inner:
            # Associated functions inherit the visibility of the reachable trait.
            # Do not traverse implementations or inherited supertrait items here.
            for child_id in inner["trait"]["items"]:
                child = index[str(child_id)]
                if "function" in child["inner"] and child["visibility"] in ("default", "public"):
                    yield ("trait function", f"{name}::{child['name']}", function_positions(child), child)
        elif "enum" in inner:
            yield from inherent_functions(index, paths, ident, inner["enum"].get("impls", []), coverage)
            for variant_id in inner["enum"]["variants"]:
                variant = index[str(variant_id)]
                if variant["visibility"] not in ("default", "public"):
                    continue
                variant_name = f"{name}::{variant['name']}"
                kind = variant["inner"]["variant"]["kind"]
                # Preserve even payload-free variant declarations.
                yield ("variant", variant_name, [], variant)
                if kind == "plain":
                    continue
                if "struct" in kind:
                    yield from field_declarations(index, variant_name, kind["struct"]["fields"], False, True)
                else:
                    yield from field_declarations(index, variant_name, kind["tuple"], True, True)
        elif "struct" in inner:
            yield from inherent_functions(index, paths, ident, inner["struct"].get("impls", []), coverage)
            kind = inner["struct"]["kind"]
            if kind == "unit":
                continue
            if "plain" in kind:
                yield from field_declarations(index, name, kind["plain"]["fields"], False)
            else:
                yield from field_declarations(index, name, kind["tuple"], True)


def capture(raw, scope):
    if raw.get("format_version") != 61:
        raise ValueError(f"unsupported rustdoc JSON format: {raw.get('format_version')!r} (expected 61)")
    if raw.get("includes_private"):
        raise ValueError("use a public-only rustdoc capture")
    index, paths = raw["index"], raw["paths"]
    root_id = str(raw["root"])
    root = index[root_id]
    crate_id, crate = root["crate_id"], root["name"]
    items, witnesses, missing = [], {}, 0
    identities = set()
    coverage = {"unsupportedInherentTargets": 0}
    members = public_members(index, paths, root_id, crate_id)
    for kind, name, positions, item in declarations(index, paths, members, coverage):
        if name in identities:
            raise ValueError(f"duplicate public declaration identity: {name}")
        identities.add(name)
        references = []
        for where, ty in positions:
            known = set()
            for reference_kind, typ in set(type_references(ty)):
                if reference_kind == "primitive":
                    known.add(typ)
                elif typ in paths:
                    known.add("::".join(paths[typ]["path"]))
                else:
                    missing += 1
            references.extend({"position": where, "type": t} for t in sorted(known))
        row = {"item": name, "kind": kind, "types": references}
        if kind == "field" and (shape := field_shape(positions[0][1], paths)) is not None:
            row["typeShape"] = shape
        if kind in ("function", "trait function", "inherent function"):
            shapes = []
            for where, ty in positions:
                shape = "()" if ty is None else field_shape(ty, paths)
                if shape is not None:
                    shapes.append({"position": where, "shape": shape})
            if shapes:
                row["typeShapes"] = shapes
        items.append(row)
        if span := span_of(item):
            witnesses[name] = span
    target = raw["target"]
    target_profile = {"triple": target["triple"],
                      "features": sorted(f["name"] for f in target["target_features"] if f["globally_enabled"])}
    graph = {"schema": 3, "rustdocFormat": raw["format_version"], "crate": crate,
             "scope": scope, "target": target_profile, "unresolved": missing, "coverage": coverage,
             "items": sorted(items, key=lambda x: x["item"])}
    return graph, witnesses


def compare(before, after):
    for k in ("schema", "rustdocFormat", "crate", "scope", "target"):
        if before[k] != after[k]:
            raise ValueError(f"mismatched {k}")
    a = {x["item"]: x for x in before["items"]}
    b = {x["item"]: x for x in after["items"]}
    rows = []
    for name in sorted(a.keys() | b.keys()):
        if a.get(name) != b.get(name):
            old, new = a.get(name, {}), b.get(name, {})
            row = {"item": name, "kind": (new or old)["kind"],
                   "change": "added" if not old else "removed" if not new else "changed",
                   "before": old.get("types", []), "after": new.get("types", [])}
            if "typeShape" in old or "typeShape" in new:
                row["fieldShape"] = {"before": old.get("typeShape"), "after": new.get("typeShape")}
            if "typeShapes" in old or "typeShapes" in new:
                row["functionShapes"] = {"before": old.get("typeShapes", []),
                                         "after": new.get("typeShapes", [])}
            rows.append(row)
    return rows


def review(before, after, before_locations, after_locations):
    rows = compare(before, after)
    lines = ["# Rust public API change evidence", "", f"Crate: `{after['crate']}` · {after['scope']}",
             f"Public declarations observed: {len(before['items'])} → {len(after['items'])}. "
             f"Changed entries: {len(rows)}. Unresolved type occurrences: "
             f"{before['unresolved']} → {after['unresolved']}.", "",
             f"Public inherent functions omitted due to unsupported impl target shapes: "
             f"{before['coverage']['unsupportedInherentTargets']} → {after['coverage']['unsupportedInherentTargets']}.", "",
             "Shows named types, primitives and supported type shapes in public free functions, "
             "trait functions, inherent functions, and struct and enum variant fields. "
             "Local re-exports lead to definitions; alias-only changes are not tracked. "
             "Locations identify declarations. Trait implementations, external re-exports, "
             "trait/generic bounds, attributes and bodies are outside scope. "
             "An empty report does not mean unchanged behavior or full API compatibility.", ""]
    for row in rows:
        name, change = row["item"], row["change"]
        lines += [f"## {change.title()} {row['kind']} · `{name}`"]
        loc = (before_locations if change == "removed" else after_locations).get(name)
        if loc:
            lines.append(f"Declaration: `{loc['path']}:{loc['line']}`.")
        for k in ("before", "after"):
            if (k == "before" and change == "added") or (k == "after" and change == "removed"):
                continue
            shape = row.get("fieldShape", {}).get(k)
            text = f"field type: `{shape}`" if shape else "; ".join(
                f"{e['position']}: `{e['type']}`" for e in row[k])
            lines.append(f"- {k.title()}: {text or 'no named types in covered positions'}")
            shapes = row.get("functionShapes", {}).get(k, [])
            if shapes:
                lines.append("  - Type shapes: " + "; ".join(
                    f"{entry['position']}: `{entry['shape']}`" for entry in shapes))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("head", type=Path)
    parser.add_argument("--scope", required=True, help="Common extraction profile; supplied by caller")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        base, base_spans = capture(json.loads(args.base.read_text()), args.scope)
        head, head_spans = capture(json.loads(args.head.read_text()), args.scope)
        delta = compare(base, head)
        report = review(base, head, base_spans, head_spans)
        args.out.mkdir(parents=True, exist_ok=True)
        for name, value in (("base", base), ("head", head), ("diff", delta),
                            ("locations", {"base": base_spans, "head": head_spans})):
            (args.out / (name + ".json")).write_text(stable(value), encoding="utf-8")
        (args.out / "review.md").write_text(report, encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"public-api evidence: {error}\n")


if __name__ == "__main__":
    main()
