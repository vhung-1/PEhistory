"""mkartifact.py — copy the built dashboard to _artifact/ for the private claude.ai copy (CLAUDE.md §11).

The claude.ai artifact is a parallel, private copy of Relative_PE_Dashboard.html. Its only change is a
shorter <title> (the artifact viewer shows the title as the page name). Run after `python build.py` and
the §4 gate, then republish _artifact/Relative_PE_Dashboard.html to the same artifact URL.
_artifact/ is gitignored: the artifact is a published copy, never a source.
"""
import pathlib
src = pathlib.Path("Relative_PE_Dashboard.html").read_text(encoding="utf-8")
old = "<title>Relative P/E Dashboard — Diversified Financials</title>"
assert src.count(old) == 1, "title not found exactly once"
out = pathlib.Path("_artifact"); out.mkdir(exist_ok=True)
(out / "Relative_PE_Dashboard.html").write_text(src.replace(old, "<title>Relative P/E Dashboard</title>", 1), encoding="utf-8")
print(f"wrote _artifact/Relative_PE_Dashboard.html ({len(src)/1e6:.2f} MB)")
