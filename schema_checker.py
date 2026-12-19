#!/usr/bin/env python3
"""Schema markup checker.

Finds the structured data on a page (JSON-LD and microdata), checks it against
the properties Google documents for each rich result, and lists what is missing
or broken.

    python schema_checker.py https://example.com/product/
    python schema_checker.py --sitemap https://example.com/sitemap.xml -o report.csv
    python schema_checker.py --file page.html

https://github.com/syedbaqarrizvi/schema-markup-checker
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser

import requests

__version__ = "1.0.0"

USER_AGENT = (
    "Mozilla/5.0 (compatible; SchemaChecker/%s; "
    "+https://baqarrizvi.net/tools/schema-markup-checker/)" % __version__
)
RULES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules.json")
ISO_DATE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$"
)


def load_rules(path: str = RULES_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        rules = json.load(fh)
    alias = {}
    for name, spec in rules["types"].items():
        alias[name] = name
        for a in spec.get("aliases", []):
            alias[a] = name
    rules["alias"] = alias
    return rules


@dataclass
class Finding:
    level: str          # "error", "warning" or "info"
    type: str           # schema type the finding belongs to
    message: str
    path: str = ""      # where in the data, e.g. Product > offers

    def as_text(self) -> str:
        where = f" ({self.path})" if self.path else ""
        return f"[{self.level}] {self.type}{where}: {self.message}"


@dataclass
class Report:
    source: str
    status: int | None = None
    formats: dict = field(default_factory=dict)   # {"json-ld": 2, "microdata": 1}
    types: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    error: str | None = None

    @property
    def errors(self) -> int:
        return sum(1 for f in self.findings if f.level == "error")

    @property
    def warnings(self) -> int:
        return sum(1 for f in self.findings if f.level == "warning")


# ---------- extraction ----------

class _Extractor(HTMLParser):
    """Collects JSON-LD script bodies and microdata items from HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.jsonld: list[str] = []
        self.items: list[dict] = []
        self._in_jsonld = False
        self._buf: list[str] = []
        self._stack: list[tuple[dict | None, str | None, int]] = []  # (item, prop-for-text, depth)
        self._depth = 0
        self._text_target: list[tuple[dict, str, list[str], int]] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "script" and a.get("type", "").lower().strip() == "application/ld+json":
            self._in_jsonld = True
            self._buf = []
            return
        self._depth += 1
        current = self._current_item()
        prop = a.get("itemprop", "").strip()
        if "itemscope" in a:
            item = {"@type": _microdata_type(a.get("itemtype", ""))}
            if prop and current is not None:
                for p in prop.split():
                    _add(current, p, item)
            else:
                self.items.append(item)
            self._stack.append((item, None, self._depth))
            if tag in VOID_TAGS:
                self._close_to(self._depth)
                self._depth -= 1
            return
        if prop and current is not None:
            value = None
            for attr in ("content", "href", "src", "datetime", "value", "data"):
                if attr in a and a[attr] != "" and not (attr in ("href", "src", "data") and tag == "meta"):
                    value = a[attr]
                    break
            if value is not None or tag in VOID_TAGS:
                for p in prop.split():
                    _add(current, p, value or "")
            else:
                self._text_target.append((current, prop, [], self._depth))
        if tag in VOID_TAGS:
            self._depth -= 1

    def handle_endtag(self, tag):
        if tag == "script" and self._in_jsonld:
            self.jsonld.append("".join(self._buf))
            self._in_jsonld = False
            return
        if tag in VOID_TAGS:
            return
        while self._text_target and self._text_target[-1][3] >= self._depth:
            item, prop, parts, _ = self._text_target.pop()
            text = re.sub(r"\s+", " ", "".join(parts)).strip()
            for p in prop.split():
                _add(item, p, text)
        self._close_to(self._depth)
        self._depth = max(0, self._depth - 1)

    def handle_data(self, data):
        if self._in_jsonld:
            self._buf.append(data)
            return
        for t in self._text_target:
            t[2].append(data)

    def _current_item(self):
        return self._stack[-1][0] if self._stack else None

    def _close_to(self, depth):
        while self._stack and self._stack[-1][2] >= depth:
            self._stack.pop()


VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
             "meta", "source", "track", "wbr"}


def _microdata_type(itemtype: str) -> str:
    first = itemtype.split()[0] if itemtype.strip() else ""
    return first.rstrip("/").rsplit("/", 1)[-1] if first else ""


def _add(item: dict, prop: str, value) -> None:
    if prop in item:
        if not isinstance(item[prop], list):
            item[prop] = [item[prop]]
        item[prop].append(value)
    else:
        item[prop] = value


def extract(html: str) -> tuple[list, list[str], list[dict]]:
    """Return (json-ld objects, json-ld parse errors, microdata items)."""
    p = _Extractor()
    p.feed(html)
    p.close()
    objects, errors = [], []
    for i, raw in enumerate(p.jsonld, 1):
        text = raw.strip()
        if not text:
            errors.append(f"JSON-LD block {i} is empty")
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            errors.append(f"JSON-LD block {i} is not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})")
            continue
        objects.extend(data if isinstance(data, list) else [data])
    return objects, errors, p.items


# ---------- validation ----------

def _types_of(node: dict) -> list[str]:
    t = node.get("@type", [])
    t = t if isinstance(t, list) else [t]
    return [str(x).rsplit("/", 1)[-1] for x in t if x]


def _get(node, path: str):
    """Resolve a dotted path; arrays are searched, the first non-empty value wins."""
    cur = [node]
    for part in path.split("."):
        nxt = []
        for c in cur:
            if isinstance(c, list):
                c_list = c
            else:
                c_list = [c]
            for x in c_list:
                if isinstance(x, dict) and part in x:
                    v = x[part]
                    nxt.extend(v if isinstance(v, list) else [v])
        cur = nxt
        if not cur:
            return None
    for v in cur:
        if v not in (None, "", [], {}):
            return v
    return None


def _has(node, alternatives: str) -> bool:
    return any(_get(node, alt) is not None for alt in alternatives.split("|"))


class Validator:
    def __init__(self, rules: dict | None = None) -> None:
        self.rules = rules or load_rules()

    def check(self, objects: list, microdata: list[dict], parse_errors: list[str]) -> tuple[list[str], list[Finding]]:
        findings = [Finding("error", "JSON-LD", e) for e in parse_errors]
        types: list[str] = []
        for obj in objects:
            if not isinstance(obj, dict):
                findings.append(Finding("error", "JSON-LD", "Top-level value is not an object"))
                continue
            ctx = json.dumps(obj.get("@context", ""))
            if not obj.get("@context"):
                findings.append(Finding("error", "JSON-LD", "Missing @context. Add \"@context\": \"https://schema.org\""))
            elif "schema.org" not in ctx:
                findings.append(Finding("warning", "JSON-LD", "@context does not point to schema.org"))
            roots = obj["@graph"] if isinstance(obj.get("@graph"), list) else [obj]
            for node in roots:
                if isinstance(node, dict):
                    if not _types_of(node):
                        findings.append(Finding("warning", "JSON-LD", "An item has no @type, so search engines cannot tell what it describes"))
                    self._walk(node, [], types, findings, top=True)
        for item in microdata:
            if not item.get("@type"):
                findings.append(Finding("warning", "Microdata", "An itemscope has no itemtype"))
            self._walk(item, [], types, findings, top=True)
        return sorted(set(types)), findings

    def _walk(self, node: dict, path: list[str], types: list[str], findings: list[Finding], top: bool = False) -> None:
        node_types = _types_of(node)
        label = node_types[0] if node_types else (path[-1] if path else "item")
        here = " > ".join(path + [label]) if path else label
        checked: set[str] = set()
        for t in node_types:
            types.append(t)
            canon = self.rules["alias"].get(t)
            if canon in checked:
                continue
            checked.add(canon)
            # Rich-result rules apply to the page's main items and their parts (offers,
            # ratings, breadcrumb items, FAQ questions). A nested reference such as an
            # author's employer is not judged as a rich result of its own.
            if not canon or (not top and canon not in self.rules["components"]):
                continue
            spec = self.rules["types"][canon]
            feature = spec["feature"]
            for req in spec.get("required", []):
                if not _has(node, req):
                    findings.append(Finding("error", t, f"Missing required property {_fmt(req)} for {feature} rich results", here))
            for rec in spec.get("recommended", []):
                if not _has(node, rec):
                    findings.append(Finding("warning", t, f"Missing recommended property {_fmt(rec)}", here))
            if spec.get("note"):
                findings.append(Finding("info", t, spec["note"], here))
        for key, value in node.items():
            if key.startswith("@"):
                continue
            values = value if isinstance(value, list) else [value]
            for v in values:
                if isinstance(v, dict):
                    self._walk(v, path + [label, key] if not path else path + [key], types, findings)
                elif isinstance(v, str):
                    self._check_value(key, v, here, label, findings)

    def _check_value(self, key: str, value: str, here: str, label: str, findings: list[Finding]) -> None:
        v = value.strip()
        if v == "":
            findings.append(Finding("warning", label, f"{key} is empty", here))
            return
        if key in self.rules["date_fields"] and not ISO_DATE.match(v):
            findings.append(Finding("warning", label, f"{key} \"{v}\" is not an ISO 8601 date, e.g. 2026-12-19 or 2026-12-19T10:00:00+04:00", here))
        if key in self.rules["url_fields"] and not re.match(r"^(https?:)?//", v) and not v.startswith("data:"):
            if v.startswith("/") or not re.match(r"^[a-z][a-z0-9+.-]*:", v, re.I):
                findings.append(Finding("warning", label, f"{key} \"{v}\" is a relative URL; use the full https:// address", here))


def _fmt(prop: str) -> str:
    alts = prop.split("|")
    return " or ".join(f"\"{a}\"" for a in alts) if len(alts) > 1 else f"\"{prop}\""


# ---------- fetching and CLI ----------

def check_html(source: str, html: str, validator: Validator | None = None, status: int | None = None) -> Report:
    validator = validator or Validator()
    objects, parse_errors, micro = extract(html)
    report = Report(source=source, status=status)
    report.formats = {"json-ld": len(objects) + len(parse_errors), "microdata": len(micro)}
    report.types, report.findings = validator.check(objects, micro, parse_errors)
    if not objects and not micro and not parse_errors:
        report.findings.append(Finding("info", "Page", "No JSON-LD or microdata found in the HTML. If your markup is added by JavaScript, this script cannot see it; test it in Google's Rich Results Test."))
    return report


def check_url(url: str, session: requests.Session | None = None, validator: Validator | None = None,
              timeout: float = 15.0) -> Report:
    session = session or new_session()
    try:
        resp = session.get(url, timeout=timeout)
    except requests.RequestException as exc:
        return Report(source=url, error=type(exc).__name__)
    if resp.status_code >= 400:
        return Report(source=url, status=resp.status_code, error=f"HTTP {resp.status_code}")
    resp.encoding = resp.encoding or resp.apparent_encoding
    return check_html(url, resp.text, validator, resp.status_code)


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


def urls_from_sitemap(sitemap_url: str, session: requests.Session, timeout: float = 15.0, _depth: int = 0) -> list[str]:
    resp = session.get(sitemap_url, timeout=timeout)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    if root.tag.endswith("sitemapindex") and _depth == 0:
        out: list[str] = []
        for loc in root.findall("sm:sitemap/sm:loc", ns):
            out += urls_from_sitemap(loc.text.strip(), session, timeout, _depth + 1)
        return out
    return [loc.text.strip() for loc in root.findall("sm:url/sm:loc", ns) if loc.text]


def write_csv(reports: list[Report], fh) -> None:
    w = csv.writer(fh)
    w.writerow(["source", "status", "types", "errors", "warnings", "level", "type", "path", "message"])
    for r in reports:
        base = [r.source, r.status or "", ";".join(r.types), r.errors, r.warnings]
        if r.error:
            w.writerow(base + ["error", "Page", "", r.error])
        elif not r.findings:
            w.writerow(base + ["ok", "", "", "No issues found"])
        for f in r.findings:
            w.writerow(base + [f.level, f.type, f.path, f.message])


def write_json(reports: list[Report], fh) -> None:
    data = [{
        "source": r.source, "status": r.status, "error": r.error, "formats": r.formats,
        "types": r.types, "errors": r.errors, "warnings": r.warnings,
        "findings": [f.__dict__ for f in r.findings],
    } for r in reports]
    json.dump(data, fh, indent=2)


def print_text(reports: list[Report], fh, show_warnings: bool = True) -> None:
    for r in reports:
        print(f"\n{r.source}", file=fh)
        if r.error:
            print(f"  could not check: {r.error}", file=fh)
            continue
        print(f"  found: {', '.join(r.types) or 'no structured data'}"
              f"  ({r.formats.get('json-ld', 0)} JSON-LD, {r.formats.get('microdata', 0)} microdata)", file=fh)
        for f in r.findings:
            if f.level == "warning" and not show_warnings:
                continue
            print("  " + f.as_text(), file=fh)
        print(f"  {r.errors} errors, {r.warnings} warnings", file=fh)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Check structured data (JSON-LD and microdata) against Google's rich result requirements.")
    p.add_argument("urls", nargs="*", help="page URLs to check")
    p.add_argument("-i", "--input", help="text file with one URL per line")
    p.add_argument("-s", "--sitemap", help="sitemap or sitemap index URL")
    p.add_argument("-f", "--file", action="append", default=[], help="local HTML file to check (repeatable)")
    p.add_argument("-o", "--output", help="save results as .csv or .json")
    p.add_argument("--errors-only", action="store_true", help="hide warnings in the console output")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--timeout", type=float, default=15.0)
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)

    urls = list(args.urls)
    if args.input:
        with open(args.input, encoding="utf-8") as fh:
            urls += [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
    session = new_session()
    if args.sitemap:
        urls += urls_from_sitemap(args.sitemap, session)
    urls = list(dict.fromkeys(urls))
    if not urls and not args.file:
        p.error("give at least one URL, --input, --sitemap or --file")

    validator = Validator()
    reports = []
    for path in args.file:
        with open(path, encoding="utf-8", errors="replace") as fh:
            reports.append(check_html(path, fh.read(), validator))
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        reports += list(pool.map(lambda u: check_url(u, session, validator, args.timeout), urls))

    if args.output:
        with open(args.output, "w", newline="", encoding="utf-8") as fh:
            (write_json if args.output.lower().endswith(".json") else write_csv)(reports, fh)
        print(f"Saved {len(reports)} pages to {args.output}", file=sys.stderr)
    print_text(reports, sys.stdout if not args.output else sys.stderr, not args.errors_only)
    total_err = sum(r.errors for r in reports) + sum(1 for r in reports if r.error)
    print(f"\nChecked {len(reports)} pages: {total_err} errors, {sum(r.warnings for r in reports)} warnings", file=sys.stderr)
    return 1 if total_err else 0


if __name__ == "__main__":
    sys.exit(main())
