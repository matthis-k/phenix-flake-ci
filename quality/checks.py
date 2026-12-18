"""Small, source-only review signals. Never execute consumer code."""
from collections import Counter
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
import re
import tomllib

from pygments.lexers.javascript import JavascriptLexer
from pygments.lexers.rust import RustLexer
from pygments.token import Comment, String


def policy_config(config):
    for key, rules in config.items():
        if key not in {"dependencies", "imports"} or not isinstance(rules, dict):
            raise ValueError("Unknown rule table")
        for patterns in rules.values():
            if not isinstance(patterns, list) or not all(
                isinstance(x, str) and x for x in patterns
            ):
                raise ValueError("Rule patterns must be nonempty strings")
    return config


@dataclass(frozen=True)
class Finding:
    rule: str
    line: int
    message: str
    # Match evidence without line numbers. Never publish source text.
    key: str
    level: str = "critical"


def masked(source, lexer):
    """Keep offsets and line breaks while removing comments and literal contents."""
    parts, comments = [], []
    for pos, kind, value in lexer.get_tokens_unprocessed(source):
        if kind in Comment or kind in String.Doc:
            if comments and comments[-1][1] == pos and not comments[-1][2].endswith("\n"):
                start, _, prior = comments.pop()
                comments.append((start, pos + len(value), prior + value))
            else:
                comments.append((pos, pos + len(value), value))
        if kind in Comment or kind in String:
            value = re.sub(r"[^\n]", " ", value)
        parts.append(value)
    return "".join(parts), comments


def line_at(text, pos):
    return text.count("\n", 0, pos) + 1


SAFETY_PREFIX = re.compile(
    r"\s*(?:let\s+(?:mut\s+)?\w+\s*(?::[^;={}]+)?=\s*|return\s+)?"
)


def rust(source, counts):
    text, comments = masked(source, RustLexer())
    counts["Rust files"] += 1
    counts["Rust public declarations"] += len(re.findall(
        r"\bpub\s+(?:(?:async|unsafe|const|extern)\s+)*(?:fn|enum|trait|type|struct|mod)\b", text))
    counts["Rust unwrap calls"] += len(re.findall(r"\.\s*unwrap\s*\(", text))
    # A safety note must be an actual comment adjacent to the operation.
    notes = [(a, b) for a, b, comment in comments
             if comment.startswith(("//", "/*")) and re.search(r"\bSAFETY:\s*\S", comment, re.I)]
    for match in re.finditer(r"\bunsafe\s*\{", text):
        counts["Rust unsafe blocks"] += 1
        # A note may precede the statement containing the operation.
        if any((b <= match.start() and SAFETY_PREFIX.fullmatch(text, b, match.start()))
               or (a >= match.end() and not text[match.end():a].strip())
               for a, b in notes):
            continue
        key = re.sub(r"\s+", "", text[match.end():match.end() + 180].split("}", 1)[0])[:80]
        yield Finding("R8.block", line_at(text, match.start()),
                      "No adjacent SAFETY note. Explain the operation's preconditions.", key)

    docs = [b for _, b, doc in comments
            if doc.lstrip().startswith(("///", "/**")) and re.search(r"#+\s+Safety\b", doc)]
    for match in re.finditer(r"\bpub\s+unsafe\s+(?:extern\s+)?fn\s+(\w+)", text):
        counts["Rust public unsafe functions"] += 1
        if not any(b <= match.start() and not text[b:match.start()].strip() for b in docs):
            yield Finding("R8.api", line_at(text, match.start()),
                          "Public unsafe function lacks a nearby Safety heading.", match[1])


# Only inspect direct children of the imported Qt Quick layouts. An extra
# brace, e.g. a handler or nested visual item, opens a separate scope.
QML_SCOPE = re.compile(
    r"(?P<open>(?:\b(?P<type>[\w.]+)\s*)?\{)|(?P<close>\})|"
    r"(?P<anchor>\banchors\.(?:fill|centerIn|left|right|top|bottom|horizontalCenter|verticalCenter|baseline))"
    r"\s*:(?!\s*(?:undefined|null)\b)"
)
LAYOUTS = ("RowLayout", "ColumnLayout", "GridLayout", "StackLayout")


def qml(path, source, counts, policy):
    # The JavaScript lexer understands QML's template strings and comments.
    text, _ = masked(source, JavascriptLexer())
    counts["QML files"] += 1
    counts["QML dynamic properties"] += len(re.findall(r"\bproperty\s+var\b", text))
    counts["QML required properties"] += len(re.findall(r"\brequired\s+property\b", text))
    # Candidate only. Some writes deliberately end a binding.
    bound = set(re.findall(r"(?m)^[ \t]*(\w+)\s*:\s*[a-z_]\w*\.\w+", text))
    for change in re.finditer(r"\bon[A-Z]\w*\s*:\s*(\w+)\s*=(?!=|>)", text):
        if change[1] in bound:
            yield Finding("Q2.write", line_at(text, change.start()),
                          "Handler writes a name also bound in this file. Check the target and lifetime.",
                          change[1], "review")
    layouts = set()
    for match in re.finditer(
        r"(?m)^[ \t]*import[ \t]+([\w.]+)(?:[ \t]+\d+(?:\.\d+)?)?(?:[ \t]+as[ \t]+(\w+))?", text
    ):
        module, alias = match.groups()
        if module == "QtQuick.Layouts":
            layouts.update((alias + "." if alias else "") + name for name in LAYOUTS)
        for glob, forbidden in policy.get("imports", {}).items():
            if fnmatchcase(path, glob) and any(
                module == name or module.startswith(name + ".") for name in forbidden
            ):
                yield Finding("Q5.import", line_at(text, match.start()),
                              "Shared control imports host module " + module + ".", module)
    stack = []
    for match in QML_SCOPE.finditer(text):
        if match["open"]:
            stack.append(match["type"])
        elif match["close"]:
            if stack:
                stack.pop()
        elif len(stack) >= 2 and stack[-2] in layouts and stack[-1]:
            key = ".".join([stack[-2], stack[-1], match["anchor"]])
            yield Finding("Q3.geometry", line_at(text, match.start()),
                          "Check " + match["anchor"] + " on a direct layout child.", key)


def cargo(source, counts, policy, inherited):
    manifest = tomllib.loads(source)
    owner = manifest.get("package", {}).get("name")
    if not owner:
        return
    counts["Cargo packages"] += 1
    for table in [manifest, *manifest.get("target", {}).values()]:
        for group in ("dependencies", "build-dependencies"):
            for name, spec in sorted(table.get(group, {}).items()):
                if isinstance(spec, dict) and spec.get("workspace"):
                    spec = inherited[name]
                dep = spec.get("package", name) if isinstance(spec, dict) else name
                counts["Cargo dependency declarations"] += 1
                patterns = policy.get("dependencies", {}).get(owner, [])
                if any(fnmatchcase(dep, pat) for pat in patterns):
                    # TOML has no source positions. Point to the manifest.
                    yield Finding("S2.dependency", 0,
                                  f"{owner} declares disallowed {group} entry {dep}.",
                                  f"{owner}/{group}/{dep}")


def analyze(path, source, policy, inherited):
    counts = Counter()
    if path.endswith(".rs"):
        found = rust(source, counts)
    elif path.endswith(".qml"):
        found = qml(path, source, counts, policy)
    elif PurePosixPath(path).name == "Cargo.toml":
        found = cargo(source, counts, policy, inherited)
    else:
        raise ValueError("Unexpected file type")
    return list(found), counts
