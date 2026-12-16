#!/usr/bin/env python3
# ruff: noqa: E501
"""Assemble the preview page from the frame, the story and the concept modules, and check each module.

    python3 kit/build.py thread     ->  dist/thread.html   the frame with that one module, for whoever builds it
    python3 kit/build.py stage      ->  dist/stage.html    the chosen Stage direction alone
    python3 kit/build.py bench      ->  dist/bench.html    the Workbench direction alone
    python3 kit/build.py all        ->  dist/index.html    every module, wrapped the way the publisher wraps it
                                        dist/page.html     the same without the wrapper: the file that is published

Run it from design/directions/src. dist/ is ignored by git so generated HTML previews are not duplicated
in version control; rebuild them on demand from the editable module sources here.

A module is one file, <id>/module.html, holding <style> and <script> only. The checks below keep three
modules from treading on each other once they share a page. A failed check is printed and the page is
still written, so you can look at it; fix every ERROR before you call the module finished.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "kit"
DIST = ROOT / "dist"
ORDER = ["thread", "stage", "bench"]  # the order the directions are shown in

# What the publisher puts around the page. Checking without it would be checking quirks mode.
SKELETON_HEAD = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
    "<style>:root{color-scheme:light;padding:env(safe-area-inset-top,0px) 0 env(safe-area-inset-bottom,0px)}"
    "body{margin:0;font:14px system-ui,sans-serif}img{max-width:100%}[hidden]{display:none!important}</style>"
    "</head><body>\n"
)
SKELETON_FOOT = "\n</body></html>\n"


def blocks(css: str):
    """Yield (prelude, body) for each top-level rule. body is None for an at-rule with no braces."""
    depth, start, body_start, prelude = 0, 0, 0, ""
    quote = ""
    for index, char in enumerate(css):
        if quote:
            if char == quote and css[index - 1] != "\\":
                quote = ""
            continue
        if char in "\"'":
            quote = char
        elif char == "{":
            if depth == 0:
                prelude, body_start = css[start:index].strip(), index + 1
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                yield prelude, css[body_start:index]
                start = index + 1
        elif char == ";" and depth == 0:
            yield css[start:index].strip(), None
            start = index + 1


def split_selectors(prelude: str) -> list[str]:
    parts, depth, current = [], 0, ""
    for char in prelude:
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current.strip())
            current = ""
        else:
            current += char
    return [part for part in [*parts, current.strip()] if part]


def check_css(css: str, name: str, problems: list[str]) -> None:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    root_class = f".k-{name}"
    for prelude, body in blocks(css):
        if not prelude:
            continue
        if prelude.startswith(("@media", "@container", "@supports", "@layer", "@starting-style")):
            if body is not None:
                check_css(body, name, problems)
        elif prelude.startswith(("@keyframes", "@-webkit-keyframes")):
            animation = prelude.split()[-1]
            if not animation.startswith(f"{name}-"):
                problems.append(f"ERROR  @keyframes {animation}: name it {name}-{animation}")
        elif prelude.startswith("@property"):
            if not prelude.split()[-1].startswith(f"--{name}-"):
                problems.append(f"ERROR  {prelude}: custom properties are named --{name}-...")
        elif prelude.startswith("@"):
            problems.append(f"ERROR  {prelude.split()[0]} is not allowed in a module")
        else:
            for selector in split_selectors(prelude):
                if selector.startswith(":root"):
                    for declaration in (body or "").split(";"):
                        prop = declaration.split(":")[0].strip()
                        if prop and prop != "color-scheme" and not prop.startswith(f"--{name}-"):
                            problems.append(
                                f"ERROR  :root may only set --{name}-... colours (found '{prop}')"
                            )
                elif not selector.startswith(root_class):
                    problems.append(
                        f"ERROR  selector '{selector[:70]}' must start with {root_class}"
                    )


FORBIDDEN = [
    (
        r"(?<![\w.$])(alert|confirm|prompt)\s*\(",
        "ERROR  alert/confirm/prompt never show in the viewer: build the step into the page",
    ),
    (r"<\s*(iframe|object|embed|link)\b", "ERROR  no iframe, object, embed or link elements"),
    (r"@import\b", "ERROR  no @import"),
    (r"""(src|href)\s*=\s*["']https?:""", "ERROR  nothing may load from the network"),
    (r"url\(\s*[\"']?https?:", "ERROR  nothing may load from the network"),
    (r"\b(fetch\s*\(|XMLHttpRequest|WebSocket\s*\()", "ERROR  no network calls"),
    (
        r"\b100v[hw]\b|\b100dv[hw]\b",
        "ERROR  the window is 1280 by 800: size from the root, never from the viewport",
    ),
    (
        r"position\s*:\s*fixed",
        "ERROR  position: fixed escapes the window: use absolute inside the root",
    ),
    (
        r"\b(localStorage|sessionStorage|indexedDB)\b",
        "ERROR  keep state in memory: a preview starts the same every time",
    ),
    (r"document\.(body|documentElement)\b", "ERROR  stay inside the root you were given"),
    (
        r"(?<![\w.])(setTimeout|setInterval|requestAnimationFrame)\s*\(",
        "ERROR  use ctx.after, ctx.every or ctx.frame so timers stop when the preview is switched away",
    ),
    (
        r"(window|document)\.addEventListener\(\s*[\"']key",
        "WARN   a key handler on the whole page also fires for the frame: listen on your root",
    ),
    (
        r"document\.(querySelector|querySelectorAll|getElementById)\b",
        "WARN   query inside your root, not the document",
    ),
    (r"[\U0001F300-\U0001FAFF☀-➿⭐⬆✅❌]", "ERROR  no emoji: draw icons as inline SVG"),
]


def check_module(text: str, name: str) -> list[str]:
    problems: list[str] = []
    for css in re.findall(r"<style[^>]*>(.*?)</style>", text, flags=re.S):
        check_css(css, name, problems)
    outside = re.sub(r"<(style|script)[^>]*>.*?</\1>", "", text, flags=re.S).strip()
    if outside:
        problems.append(
            "ERROR  a module holds only <style> and <script>: build the markup in mount()"
        )
    if not re.search(r"AWO\.register\(\s*\{", text):
        problems.append("ERROR  the module never calls AWO.register({...})")
    if not re.search(rf"""\bid\s*:\s*["']{name}["']""", text):
        problems.append(f"ERROR  register with id: '{name}'")
    for pattern, message in FORBIDDEN:
        found = re.search(pattern, text)
        if found:
            line = text.count("\n", 0, found.start()) + 1
            problems.append(f"{message}  (line {line}: {found.group(0)[:40]!r})")
    for match in re.finditer(r"""\bid\s*=\s*["']([^"'${]+)""", text):
        if not match.group(1).startswith(f"{name}-"):
            problems.append(
                f'ERROR  id="{match.group(1)}": prefix ids with {name}-, or use a class'
            )
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", text, flags=re.S)
    if scripts and not all(
        re.match(r"\s*(/\*.*?\*/\s*|//[^\n]*\n\s*)*\(\s*(function|\(\s*\)\s*=>)", s, flags=re.S)
        for s in scripts
    ):
        problems.append(
            "ERROR  wrap each <script> in (function () { ... })(); so nothing leaks into the page"
        )
    return problems


def assemble(names: list[str]) -> tuple[str, dict[str, list[str]]]:
    hub = (KIT / "hub.html").read_text(encoding="utf-8")
    story = "<script>\n" + (KIT / "story.js").read_text(encoding="utf-8") + "</script>"
    modules, report = [], {}
    for name in names:
        path = ROOT / name / "module.html"
        if not path.exists():
            report[name] = [f"ERROR  {path} does not exist yet"]
            continue
        text = path.read_text(encoding="utf-8")
        report[name] = check_module(text, name)
        modules.append(f"<!-- ===== {name} ===== -->\n{text}")
    compare = KIT / "compare.js"
    compare_text = (
        f"<script>\n{compare.read_text(encoding='utf-8')}</script>"
        if compare.exists() and len(names) > 1
        else ""
    )
    page = (
        hub.replace("<!--STORY-->", story)
        .replace("<!--MODULES-->", "\n".join(modules))
        .replace("<!--COMPARE-->", compare_text)
    )
    return page, report


def main() -> int:
    target = sys.argv[1] if len(sys.argv) > 1 else "all"
    DIST.mkdir(exist_ok=True)
    names = ORDER if target == "all" else [target]
    if target != "all" and target not in ORDER:
        print(f"unknown module {target!r}; choose one of {', '.join(ORDER)} or 'all'")
        return 2
    page, report = assemble(names)
    out = DIST / ("index.html" if target == "all" else f"{target}.html")
    out.write_text(SKELETON_HEAD + page + SKELETON_FOOT, encoding="utf-8")
    if target == "all":
        (DIST / "page.html").write_text(page, encoding="utf-8")
    errors = 0
    for name, problems in report.items():
        errors += sum(1 for line in problems if line.startswith("ERROR"))
        print(f"{name}: " + ("clean" if not problems else f"{len(problems)} to look at"))
        for line in problems:
            print("   " + line)
    print(f"wrote {out}  ({len(page) // 1024} KB)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
